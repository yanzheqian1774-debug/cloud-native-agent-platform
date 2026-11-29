# ruff: noqa: F401,F811 -- Reuse the original isolated normal owner fixtures.
"""Normal six-phase Model publications before finite per-account composition."""

from catalogue_budget_normal_support import budget_services
from catalogue_multisource_live_support import authority
from test_context_call_admission import env
from test_openai_responses_draft_adapter import _ResponsesHandler, mock_responses
from test_recovery_bound_understanding import setup
from test_subject_phase_support import publish_phase, register_phase_descriptors


def test_old_v5_needs_data_real_goal_supplement_uses_current_v6(
    env, setup, mock_responses, tmp_path, monkeypatch, request
):
    """Real normal factory/owners; no transport outcome or budget guard is mocked."""
    import json
    from dataclasses import replace
    from hashlib import sha256
    from pathlib import Path
    from types import SimpleNamespace as NS

    from agent_console.catalogue_dialogue_composition import (
        parse_registered_profile as v5_profile,
    )
    from agent_console.catalogue_multisource_composition import parse_registered_profile
    from agent_console.draft_assistance_api import install_draft_assistance_routes
    from agent_console.model_policy_approval import PinnedFile
    from agent_console.native_document_resource_bundle import resource_content
    from agent_console.plan_suggestion_runtime import build_planning_runtime
    from agent_console.planning_call_admission import PlanningCallAdmission
    from agent_console.provider_budget_subject_basis import issue_subject_basis_grants
    from agent_console.task_delegation import configured_limits
    from agent_console.test_subject_composition import TestSubjectComposition
    from agent_console.test_subject_identity import TEST_SUBJECTS
    from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff
    from budget_context_adoption_fixture import M, pin
    from catalogue_multisource_live_support import knowledge_policy
    from test_catalogue_dialogue_integration import prepare_business_source
    from test_local_accounts_postgres import login
    from test_subject_policy_support import (
        add_actual_admin_account,
        automatic_policy,
        configure_requestability,
        funding_root,
        leaf_files,
    )

    e = env
    grants, authorizer = authority(e, setup)
    add_actual_admin_account(e, grants, setup[2])
    authorizer.controller.readiness.generation = grants.generation.generation
    previous, current, old_composition, _ = budget_services(
        e,
        tmp_path,
        mock_responses,
        request,
        monkeypatch,
        extra_context_roots=register_phase_descriptors,
        planning_root=True,
    )
    foundation = e.combined_budget.basis.original
    services, runtime_pins = {}, {}
    for row in foundation.extra_roots:
        services[row.kind], runtime_pins[row.kind] = publish_phase(
            foundation, row, tmp_path, request
        )
    services["STRUCTURED"] = previous
    runtime_pins["STRUCTURED"] = foundation.command["oldRuntime"]
    runtime_pins["V5"] = foundation.command["newRuntime"]
    runtime_pins["V6"] = e.combined_budget.basis.command["newRuntime"]
    v5 = old_composition.retained_compositions[0].service
    prepare_business_source(e, tmp_path)
    selected = dict(
        source=e.consumer_refs["knowledge"].model_dump(mode="json"),
        sourceContentDigest=sha256(
            resource_content(e.actual_source_setup, rule_bound=True)["knowledge"][
                "content"
            ].encode()
        ).hexdigest(),
        sourceSchema=e.actual_source_setup["schemaVersion"],
    )
    _, read_policy, _automation = knowledge_policy(e, tmp_path, count=2)
    from agent_console.test_resource_read_policy import TestReadTarget

    ref = e.consumer_refs["knowledge"]
    from agent_console.workbench_prepared_resources import reference

    read_policy = read_policy.model_copy(
        update={
            "subjects": tuple(TEST_SUBJECTS),
            "targets": (
                *read_policy.targets,
                TestReadTarget(
                    owner="KNOWLEDGE",
                    action="READ_RESOURCE",
                    resource=reference("knowledge", ref.resource_id, ref.revision_id),
                    digest=ref.digest,
                    purpose="READONLY_WORK_EXECUTION",
                ),
            ),
        }
    )
    setup[2].authenticator._generation_provider = lambda: grants.generation

    policy_pins, parsed = {}, []
    for key, service in services.items():
        cfg = configured_limits(
            service.profile, service.transport.configuration, service.budget
        )
        policy_pins[key], policy = automatic_policy(
            foundation, service.profile, cfg, runtime_pins[key], tmp_path, key
        )
        parsed.append(policy)
    for key, service, donor in (
        ("V5", v5, e.combined_budget.basis.prior),
        ("V6", current, e.combined_budget.receipt),
    ):
        cfg = configured_limits(
            service.profile, service.transport.configuration, service.budget
        )
        policy_pins[key], policy = automatic_policy(
            foundation,
            service.profile,
            cfg,
            runtime_pins[key],
            tmp_path,
            key,
            donor=donor,
        )
        parsed.append(policy)
    pp = pin(tmp_path, "planning-runtime-exact.json", foundation.planning_runtime)
    Path(foundation.planning_runtime["pepperFile"]).write_bytes(
        b"synthetic-finite-subject-pepper-32bytes"
    )
    Path(foundation.planning_runtime["pepperFile"]).chmod(0o600)
    from agent_console.draft_assistance_bootstrap import _profile
    from agent_console.draft_provider_budget_postgres import PostgresProviderCallBudget
    from agent_console.provider_profile_pricing import prepare_revision

    planning_profile, _, _, raw_budget = _profile(
        foundation.planning_runtime, planning=True
    )
    pricing = PostgresProviderCallBudget(
        e.repo.pool.conninfo,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=planning_profile,
        ledger_id=raw_budget["ledgerId"],
        allowance_id=raw_budget["allowanceId"],
        profile_pricing_root_digest=raw_budget["profilePricingRootDigest"],
        call_cap=raw_budget["callCap"],
        total_cost_cap_microusd=raw_budget["totalCostCapMicrousd"],
        input_price_microusd_per_million_tokens=raw_budget[
            "inputPriceMicrousdPerMillionTokens"
        ],
        output_price_microusd_per_million_tokens=raw_budget[
            "outputPriceMicrousdPerMillionTokens"
        ],
    )
    request.addfinalizer(pricing.close)
    with pricing._connection() as c:
        prepare_revision(c, pricing)
    planning_runtime = build_planning_runtime(
        database_url=e.repo.pool.conninfo,
        runtime_configuration_path=Path(pp["path"]),
        migrations_path=M,
        environment={
            "PROVIDER_BUDGET_EXTENSION_POLICY": str(tmp_path / "selector.json")
        },
    )
    request.addfinalizer(planning_runtime.close)
    policy_pins["PLANNING"], policy = automatic_policy(
        foundation,
        planning_runtime.budget.profile,
        foundation.planning_limits,
        pp,
        tmp_path,
        "PLANNING",
        planning=True,
    )
    parsed.append(policy)
    configure_requestability(grants, parsed)
    funding, funding_pin = funding_root(e, services["ROOT"], tmp_path)
    planning = PlanningCallAdmission(e.admission.delegation, foundation.planning_limits)
    planning.migrate()
    e.admission.planning = planning
    leaves = [
        leaf_files(
            principal,
            funding,
            funding_pin,
            services,
            runtime_pins,
            current,
            v5,
            policy_pins,
            selected,
            e,
            tmp_path,
        )
        for principal in TEST_SUBJECTS
    ]
    group_pin = pin(
        tmp_path,
        "finite-subject-set.json",
        dict(
            schemaVersion="f3-catalogue-test-subject-set.v1",
            enabled=True,
            runtimeFiles={key: runtime_pins[key] for key in services},
            currentRuntime=runtime_pins["V6"],
            leaves=leaves,
        ),
    )
    from agent_console.catalogue_multisource_runtime import build_binding

    group = build_binding(
        current,
        group_pin["path"],
        database_url=e.repo.pool.conninfo,
        migrations_path=M,
        subject_templates=services,
    )
    assert isinstance(group, TestSubjectComposition)
    request.addfinalizer(group.close)
    from test_subject_cold_start_support import cold_start

    monkeypatch.setenv("CONVERSATION_GOAL_SLOTS_ENABLED", "1")
    composition = cold_start(
        e,
        setup,
        group,
        services,
        planning_runtime,
        read_policy,
        funding_pin,
        leaves,
        tmp_path,
        monkeypatch,
        request,
    )

    from agent_console.workbench_bff import SESSION_COOKIE
    from fastapi.testclient import TestClient
    from test_subject_clarify_version_support import clarify_to_current

    sessions = composition.foundation.sessions
    secret = login(sessions, "reviewer324")
    session, ctx = sessions.authenticate_session(secret.value)
    reviewer = NS(
        secret=secret,
        context=ctx,
        headers={
            "origin": "https://testserver",
            "x-csrf-token": sessions.issue_csrf(session),
        },
    )
    with TestClient(composition.application, base_url="https://testserver") as client:
        client.cookies.set(SESSION_COOKIE, secret.value)
        clarify_to_current(
            client, e, group, composition.application, sessions, reviewer
        )
