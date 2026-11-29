# ruff: noqa: F811 -- Shared pytest fixture imports.
"""Real persisted Native command/Skill/Model journal and original one-budget owner.

No provider is invoked. The synthetic Skill stops at the inspected budget port.
"""

import copy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.draft_assistance import DraftAssistanceError, ProviderBudgetQuote
from agent_console.execution_domain import ScopeIdentity, VersionedAggregate
from agent_console.execution_postgres import PostgresExecutionAuthorityRepository
from agent_console.model_governance import ModelGovernanceError
from agent_console.native_loop_journal import NativeLoopJournal
from agent_console.native_loop_runtime import NativeLoopRuntime
from agent_console.plan_suggestion_postgres import PostgresPlanningRepository
from agent_console.prepared_execution_application import PreparedExecutionApplication
from agent_console.prepared_native_composition import POLICY
from agent_console.prepared_native_coordinator import PreparedNativeCoordinator
from agent_console.prepared_native_skill import PreparedNativeSkillCaller
from agent_console.provider_budget_subject_basis import (
    SCOPE,
    configure_native_subject_budget,
    configure_subject_basis,
    native_subject_budget_call,
)
from agent_console.skill_executor import SkillExecutorRegistry
from agent_console.skill_invocation_application import FixedReadOnlyPolicyAuthority
from agent_console.skill_invocation_composition import compose_governed_skill_invocation
from agent_console.synthetic_cost_skill import SyntheticCostSkillExecutor
from budget_context_adoption_fixture import M, pin
from psycopg.types.json import Jsonb
from test_prepared_native_pipeline import record_synthetic_native_unknown
from test_provider_budget_subject_automatic_postgres import automatic
from test_provider_budget_subject_basis_postgres import (  # noqa: F401
    isolated_database,
    ready,
    rows,
)


@pytest.fixture
def native_case(isolated_database, tmp_path, request, monkeypatch):
    import budget_context_adoption_fixture as base
    import prepared_execution_support as support
    import test_provider_budget_subject_basis_postgres as prior
    from test_prepared_result_review import seed_criteria

    original_setup = base.setup
    monkeypatch.setattr(
        prior, "setup", lambda *a, **kw: original_setup(*a, **kw, planning_root=True)
    )
    v = ready.__wrapped__(isolated_database, tmp_path, request)
    a = automatic.__wrapped__(
        v, tmp_path, NS(param="ROOT_EXTENSION", addfinalizer=request.addfinalizer)
    )
    assert a.policy.source.planning
    # Existing source owner migrations and normal authoring/approval fixture.
    with a.owner._connection() as c:
        for version in range(1, 13):
            c.execute(next(M.glob(f"{version:04d}_*.sql")).read_text())
    native = PostgresExecutionAuthorityRepository(
        isolated_database, migration_path=M / "0008_execution_runtime_authority.sql"
    )
    native.migrate()
    request.addfinalizer(native.pool.close)
    native.migrate_native_dispatch(M / "0022_native_execution_dispatch.sql")
    planning = PostgresPlanningRepository(native.pool)
    planning.migrate()
    orig_preparation = support.preparation
    monkeypatch.setattr(
        support,
        "preparation",
        lambda: orig_preparation().model_copy(
            update=dict(namespace=SCOPE[0], security_domain=SCOPE[1])
        ),
    )
    p = support.seed(planning, synthetic_skill="cost", evidence_ready=False)
    seed_criteria(planning, p)
    scope = ScopeIdentity(*SCOPE)
    native.create_aggregate(
        "runtime_instance",
        VersionedAggregate(scope, "native", 1, dict(current_generation=1)),
    )
    native.create_aggregate(
        "agent_instance",
        VersionedAggregate(
            scope,
            "agent",
            1,
            dict(
                agent_revision_id="1",
                agent_definition_id="agent-definition",
                agent_digest="a" * 64,
                runtime_instance_id="native",
                kubernetes_agent_name="fixture-cost-agent",
            ),
        ),
    )
    options = getattr(request, "param", {})
    if not isinstance(options, dict):
        options = {}
    subject = options.get("subject", "human:demo323-requester")
    context = v.contexts[subject]
    principal = NS(principal_id=subject, tenant_id=SCOPE[0], security_domain=SCOPE[1])
    authority = support.ExactTestAuthority(p)
    authority.allowed.update(
        f"skill-invocation:prepared:{p.digest}:{t.task_id}:1" for t in p.participants
    )
    with native.pool.connection() as c, c.transaction():
        c.execute(
            "UPDATE execution_authority.evidence_cutover SET state='POSTGRES_"
            "ACTIVE',authoritative_writer='POSTGRES'"
        )
        c.execute(
            (
                "INSERT INTO execution_authority.prepared_candidates(namespace,se"
                "curity_domain,digest,plan_id,plan_version,record,prepared_by) VA"
                "LUES(%s,%s,%s,%s,%s,%s,%s)"
            ),
            (
                *SCOPE,
                p.digest,
                p.plan_id,
                p.plan_version,
                Jsonb(p.model_dump(mode="json")),
                subject,
            ),
        )
        PreparedExecutionApplication(c, principal, authority).start(p, "native-start")
        PreparedNativeCoordinator(native)(
            NS(
                connection=c,
                context=context,
                authority=authority,
                policy_generation=v.owner.subject_basis_generation.generation,
                recovery_epoch=1,
            ),
            p,
        )
    claim = native.claim_next("budget-test")
    assert claim
    native.permit_effect(claim, "budget-test-task", lambda *_: True)
    native.record_kubernetes_correlation(
        claim, "budget-test-task", "synthetic-no-kubernetes"
    )
    command = claim.command
    holder = {}

    class BudgetBoundary(SyntheticCostSkillExecutor):
        def invoke(self, invocation_id, operation, inputs, timeout_ms):
            key = invocation_id + ":0:MODEL"
            journal = NativeLoopJournal(native.pool, scope, invocation_id)
            assert journal.claim(key, "7" * 64) is None
            carrier = native_subject_budget_call(
                owner, runtime, command, invocation_id, key, current
            )
            identity = NS(
                scope=owner.profile.scope,
                invocation_id=key,
                profile_revision_id=owner.profile.profile_revision_id,
                native_subject_budget_call=carrier,
            )
            holder.update(identity=identity, carrier=carrier, skill=invocation_id)
            return super().invoke(invocation_id, operation, inputs, timeout_ms)

    skills = compose_governed_skill_invocation(
        isolated_database,
        M,
        None,
        FixedReadOnlyPolicyAuthority(POLICY),
        SkillExecutorRegistry((BudgetBoundary(),)),
    )
    request.addfinalizer(skills.close)
    ref = pin(
        tmp_path,
        "native-loop.json",
        dict(
            purpose="NATIVE_TASK_DECISION_V1",
            maximumDecisions=8,
            authorizationMode="EXACT_ORIGINAL_SUBJECT",
            subject=subject,
            expiresAt=a.policy.expiresAt.isoformat(),
            modelRuntimeFile=a.policy.source.runtime.path,
            modelRuntimeDigest=a.policy.source.runtime.sha256,
            ledgerId=a.owner.ledger_id,
        ),
    )
    if options.get("consumer"):
        document = __import__("json").loads(Path(ref["path"]).read_text())
        document["subjectBudgetPolicy"] = a.ref
        ref = pin(tmp_path, "native-loop.json", document)
    selection = pin(tmp_path, "selection.json", v.e.selection)
    Path(a.policy.source.runtime.read()["pepperFile"]).write_bytes(
        b"synthetic-budget-native-pepper-32bytes"
    )

    def authorize(c, actual):
        assert actual == command
        # The normal caller still resolves independent Skill authority below.
        active = c.execute(
            "SELECT generation,recovery_epoch FROM authorization_admin.active"
            "_generation WHERE singleton=true"
        ).fetchone()
        return (
            active["generation"] == actual.authority_generation.value
            and active["recovery_epoch"] == actual.recovery_epoch.value
        )

    runtime = NativeLoopRuntime(
        ref["path"],
        native.pool,
        isolated_database,
        M,
        a.grants.authorization,
        a.grants.generation,
        lambda *_: "synthetic-exact-skill",
        authorize_current=authorize,
        environment={"PROVIDER_BUDGET_EXTENSION_POLICY": selection["path"]},
        **({"subject_grant_service": a.grants} if options.get("consumer") else {}),
    )
    request.addfinalizer(runtime.close)
    owner = runtime.model.budget
    if options.get("consumer"):
        assert owner.delegation_configuration == a.owner.delegation_configuration
        assert runtime.subject_budget_enabled is True
        assert owner.native_subject_budget_runtime is runtime
        assert owner.subject_basis_policy == a.ref
    else:
        owner.delegation_configuration = a.owner.delegation_configuration
        configure_subject_basis(
            owner,
            a.ref,
            a.grants.generation,
            a.grants.authorization,
            grant_service=a.grants,
        )
        configure_native_subject_budget(owner, runtime)

    def current(c):
        return authorize(c, command)

    caller = PreparedNativeSkillCaller(
        native.pool, skills, lambda *_: "synthetic-exact-skill"
    )
    # This real owner persists the original Skill claim before entering the
    # registered synthetic executor. It does not run Native model/provider code.
    caller.invoke(command)
    assert holder
    return NS(
        a=a,
        owner=owner,
        runtime=runtime,
        command=command,
        native=native,
        holder=holder,
        quote=ProviderBudgetQuote(10, 8192, 8202),
        claim=claim,
    )


def test_native_subject_real_claim_single_reservation_dispatch_and_late_settlement(
    native_case,
):
    n = native_case
    identity = n.holder["identity"]
    owner = n.owner
    old = {
        t: copy.deepcopy(rows(owner, "draft_provider_budget." + t))
        for t in [
            "allowances",
            "extensions",
            "extension_activations",
            "policies",
            "settlements",
        ]
    }
    reservation = owner.reserve("native-model-budget", identity, n.quote)
    assert owner.reserve("native-model-budget", identity, n.quote) == reservation
    with owner.dispatch_guard(identity, n.quote):
        pass
    assert len(rows(owner, "draft_provider_budget.reservations")) == 1
    binding = rows(owner, "draft_provider_budget.reservation_extension_basis")[0][
        "record"
    ]
    assert binding["schemaVersion"] == "provider-budget-extension-basis.v3"
    assert binding["nativeSubjectBasis"]["commandDigest"] == n.command.digest
    for table, data in old.items():
        assert rows(owner, "draft_provider_budget." + table) == data
    from agent_console.draft_assistance import ObservationState, ProviderObservation

    record_synthetic_native_unknown(
        n.native,
        n.claim,
        n.command,
        "SYNTHETIC_OBSERVATION_LOST_NO_PROVIDER",
        datetime.now(UTC),
    )
    owner.record_usage(
        "native-unknown-held",
        reservation,
        ProviderObservation("native-unknown-held", ObservationState.UNKNOWN),
    )
    assert not rows(owner, "draft_provider_budget.settlements")
    unknown = copy.deepcopy(rows(owner, "execution_authority.native_dispatch_commands"))
    with pytest.raises(DraftAssistanceError, match="NATIVE_SUBJECT_DISPATCH_CHANGED"):
        owner.reserve("native-model-budget", identity, n.quote)
    # UNKNOWN held: no settlement remains conservatively reserved. Permission
    # withdrawal blocks NEW dispatch but must not erase a late real observation.
    with owner._connection() as c:
        c.execute(
            "UPDATE browser_identity.local_accounts SET status='DISABLED' WHE"
            "RE account_id='local-account:demo324'"
        )
    with (
        pytest.raises((DraftAssistanceError, AuthorityError, ModelGovernanceError)),
        owner.dispatch_guard(identity, n.quote),
    ):
        pass
    owner.record_usage(
        "native-late-usage",
        reservation,
        ProviderObservation(
            "native-late", ObservationState.UNKNOWN, input_tokens=2, output_tokens=3
        ),
    )
    assert owner.read_settlement(reservation) is not None
    assert rows(owner, "execution_authority.native_dispatch_commands") == unknown
    assert len(rows(owner, "draft_provider_budget.reservations")) == 1


@pytest.mark.parametrize("fault", ["actor", "task", "basis"])
def test_native_subject_changed_trusted_tuple_refuses_without_reservation(
    native_case, fault
):
    n = native_case
    identity = n.holder["identity"]
    carrier = n.holder["carrier"]
    if fault == "actor":
        carrier = replace(
            carrier, command=replace(n.command, principal_id="human:demo323-approver")
        )
    elif fault == "task":
        carrier = replace(carrier, skill_invocation_id="another-skill")
    else:
        n.owner.subject_basis_policy = {
            **n.owner.subject_basis_policy,
            "sha256": "0" * 64,
        }
    identity.native_subject_budget_call = carrier
    with pytest.raises((DraftAssistanceError, AuthorityError, ModelGovernanceError)):
        n.owner.reserve("native-wrong-" + fault, identity, n.quote)
    assert rows(n.owner, "draft_provider_budget.reservations") == []
