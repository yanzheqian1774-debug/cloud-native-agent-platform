# ruff: noqa: F401,F811 -- Reuse the original isolated normal owner fixtures.
"""Normal six-phase Model publications before finite per-account composition."""

from catalogue_budget_normal_support import budget_services
from catalogue_multisource_live_support import authority
from test_context_call_admission import env
from test_openai_responses_draft_adapter import _ResponsesHandler, mock_responses
from test_recovery_bound_understanding import setup
from test_subject_phase_support import publish_phase, register_phase_descriptors


def test_normal_phase_models_factory_exact_descriptors(
    env, setup, mock_responses, tmp_path, monkeypatch, request
):
    e = env
    authority(e, setup)
    _previous, current, _composition, _budgets = budget_services(
        e,
        tmp_path,
        mock_responses,
        request,
        monkeypatch,
        extra_context_roots=register_phase_descriptors,
    )
    foundation = e.combined_budget.basis.original
    roots = foundation.extra_roots
    assert {x.kind for x in roots} == {
        "ROOT",
        "RELATION",
        "ADOPTION",
        "SOURCE_ADOPTION",
        "TYPED_ANSWER",
    }
    services = {}
    for row in roots:
        service, _runtime = publish_phase(foundation, row, tmp_path, request)
        assert service.profile == row.profile
        assert service.transport.configuration == row.configuration
        services[row.kind] = service
    assert len({s.profile.profile_revision_id for s in services.values()}) == 5
    assert all(
        s.profile.binding.resource_id == current.profile.binding.resource_id
        for s in services.values()
    )
    assert not _ResponsesHandler.requests


def test_three_real_subject_chains_issue_exact_phase_bases(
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
    _, read_policy, automation = knowledge_policy(e, tmp_path, count=2)
    read_policy = read_policy.model_copy(update={"subjects": tuple(TEST_SUBJECTS)})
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
    group.before_routes(
        e.admission,
        previous,
        grants,
        authorizer,
        lambda c, ctx, kind, result, **kw: result,
        planning_runtime.budget,
    )
    app = create_workbench_bff(
        setup[2],
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        operations=(),
        conversation_database_url=e.repo.pool.conninfo,
        route_installers=(install_draft_assistance_routes(e.draft, previous),),
    )
    app.state.test_resource_read_policy = read_policy
    group.after_actions(app, automation, app.state.conversation_actions)
    for principal, account in TEST_SUBJECTS.items():
        secret = login(setup[2], account.removeprefix("local-account:"))
        _, context = setup[2].authenticate_session(secret.value)
        assert context.principal_id == principal
        leaf = group.registry.for_context(context)
        for service in (leaf.root, leaf.routing, *leaf.retained, leaf.current):
            admission = service.authorization.context_admission
            owner = admission.subject_basis_budget_owner
            with owner._connection() as c:
                fields = issue_subject_basis_grants(c, owner, context).record_fields()
                assert (
                    fields["subject_authorization_digest"]
                    == admission.subject_basis_policy_digest
                )
                assert (
                    fields["authorization_digest"]
                    == foundation.command["authorizationDigest"]
                )
        with planning_runtime.budget._connection() as c:
            fields = issue_subject_basis_grants(
                c, planning_runtime.budget, context
            ).record_fields()
            assert (
                fields["subject_authorization_digest"]
                == policy_pins["PLANNING"]["sha256"]
            )
    assert not _ResponsesHandler.requests
    from test_subject_transport_support import exercise_three_subject_bff

    exercise_three_subject_bff(e, group, app, setup[2], tmp_path)
