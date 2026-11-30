# ruff: noqa: F401,F811 -- Reuse the original isolated normal owner fixtures.
"""Normal six-phase Model publications before finite per-account composition."""

from catalogue_budget_normal_support import budget_services
from catalogue_multisource_live_support import authority
from test_context_call_admission import env
from test_openai_responses_draft_adapter import _ResponsesHandler, mock_responses
from test_recovery_bound_understanding import setup
from test_subject_phase_support import publish_phase, register_phase_descriptors


def timeout_phase_descriptors(seed):
    # Reserve 8/9/10/11 for the real bounded→same-v6 timeout lineage.
    return register_phase_descriptors(seed, start_ordinal=20)


def test_timeout120_three_subjects_normal_cold_and_historical_roots(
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
        extra_context_roots=timeout_phase_descriptors,
        planning_root=True,
        byte_cap_transition=True,
        source_model9=True,
        authorization_digest="c59064288262b1227c0280bf504d463d58f1146d85cedeb289694402c1f29a6c",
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
    # All original metadata/Model/funding inputs above are real normal owners.
    # Normalize the synthetic fixture's purpose authorization to each actual
    # Experience file before any invocation/provenance exists.
    from dataclasses import asdict, replace

    from agent_console.catalogue_dialogue_runtime import load as load_v5
    from agent_console.catalogue_multisource_runtime import build_binding
    from agent_console.catalogue_multisource_runtime import load as load_v6
    from agent_console.draft_assistance_bootstrap import (
        build_draft_assistance_composition,
    )
    from agent_console.provider_budget_context_adoption import prepare
    from budget_timeout_successor_fixture import setup_timeout
    from test_subject_cold_start_support import cold_start
    from test_subject_timeout_policy_support import derive_subject_metadata

    def read(ref):
        return json.loads(Path(ref["path"]).read_text())

    for leaf in leaves:
        if leaf["principal"] == "human:demo323-approver":
            continue
        current_doc = read(leaf["currentPolicy"])
        oldref = current_doc["retainedReaders"][0]
        olddoc = json.loads(Path(oldref["policyPath"]).read_text())
        purpose = replace(
            load_v5(oldref["policyPath"]).purpose(),
            authorization_reference_digest=leaf["experiencePolicy"]["sha256"],
        )
        olddoc["metadataPurpose"] = {
            **asdict(purpose),
            "expires_at": purpose.expires_at.isoformat(),
        }
        olddoc["metadataPurposeDigest"] = purpose.policy_digest
        oldpin = pin(
            tmp_path, leaf["accountId"].split(":")[-1] + "-exact-v5.json", olddoc
        )
        current_doc["predecessorRoutingPolicyDigest"] = __import__(
            "agent_console.task_delegation", fromlist=["digest"]
        ).digest(olddoc)
        current_doc["retainedReaders"][0].update(
            policyPath=oldpin["path"], policySha256=oldpin["sha256"]
        )
        purpose = replace(
            load_v6(leaf["currentPolicy"]["path"]).purpose(),
            authorization_reference_digest=leaf["experiencePolicy"]["sha256"],
        )
        current_doc["metadataPurpose"] = {
            **asdict(purpose),
            "expires_at": purpose.expires_at.isoformat(),
        }
        current_doc["metadataPurposeDigest"] = purpose.policy_digest
        leaf["currentPolicy"] = pin(
            tmp_path, leaf["accountId"].split(":")[-1] + "-exact-v6.json", current_doc
        )
    old_group = {**read(group_pin), "leaves": leaves}
    group_pin = pin(tmp_path, "original-exact-subject-set.json", old_group)
    old_bytes = {
        ref["path"]: Path(ref["path"]).read_bytes()
        for row in leaves
        for ref in (
            row["experiencePolicy"],
            row["currentPolicy"],
            row["ownedBusinessPolicy"],
            *row["phasePolicies"].values(),
            *row["budgetPolicies"].values(),
        )
    }
    timeout = setup_timeout(
        e.repo.pool.conninfo,
        tmp_path,
        request,
        prior=e.combined_budget.basis,
    )
    receipt = prepare(timeout.owner, timeout.command)
    newest = build_draft_assistance_composition(
        database_url=e.repo.pool.conninfo,
        runtime_configuration_path=Path(timeout.command["newRuntime"]["path"]),
        migrations_path=M,
        catalogue_multisource=True,
    )
    request.addfinalizer(newest.close)
    cfg = configured_limits(
        newest.service.profile,
        newest.service.transport.configuration,
        newest.service.budget,
    )
    new_budget, policy = automatic_policy(
        foundation,
        newest.service.profile,
        cfg,
        timeout.command["newRuntime"],
        tmp_path,
        "TIMEOUT120",
        donor=receipt,
    )
    configure_requestability(grants, [policy])
    new_leaves = []
    for leaf in leaves:
        child_dir = tmp_path / ("derived-" + leaf["accountId"].split(":")[-1])
        child_dir.mkdir()
        new, continuity, root_digest, predecessor_digest = derive_subject_metadata(
            leaf, group_pin, new_budget, child_dir
        )
        current_doc = read(leaf["currentPolicy"])
        current_doc["configuration"] = cfg
        if continuity is not None:
            current_doc.update(
                subjectRootContinuation=continuity,
                predecessorUnderstandingPolicyDigest=root_digest,
                predecessorRoutingPolicyDigest=predecessor_digest,
            )
        p = load_v6(leaf["currentPolicy"]["path"]).purpose()
        p = replace(
            p,
            profile_revision=newest.service.profile.profile_revision_id,
            profile_digest=newest.service.profile.profile_digest,
            authorization_reference_digest=new["experiencePolicy"]["sha256"]
            if continuity is not None
            else p.authorization_reference_digest,
        )
        current_doc["metadataPurpose"] = {
            **asdict(p),
            "expires_at": p.expires_at.isoformat(),
        }
        current_doc["metadataPurposeDigest"] = p.policy_digest
        current_doc["retainedReaders"].append(
            dict(
                runtimePath=old_group["currentRuntime"]["path"],
                runtimeSha256=old_group["currentRuntime"]["sha256"],
                policyPath=leaf["currentPolicy"]["path"],
                policySha256=leaf["currentPolicy"]["sha256"],
            )
        )
        new["currentPolicy"] = pin(child_dir, "current-timeout.json", current_doc)
        new_leaves.append(new)
    new_group = pin(
        tmp_path,
        "current-timeout-group.json",
        {
            **old_group,
            "currentRuntime": timeout.command["newRuntime"],
            "leaves": new_leaves,
        },
    )
    group = build_binding(
        newest.service,
        new_group["path"],
        database_url=e.repo.pool.conninfo,
        migrations_path=M,
        subject_templates=services,
    )
    request.addfinalizer(group.close)
    composition = cold_start(
        e,
        setup,
        group,
        services,
        planning_runtime,
        read_policy,
        funding_pin,
        new_leaves,
        tmp_path,
        monkeypatch,
        request,
    )
    assert composition.application is not None
    assert len(group.children) == 3
    for leaf, chain, child in group.children:
        assert child.service.profile.total_timeout_seconds == 120
        old_services = [c.service for c in child.retained_compositions]
        assert {s.profile.total_timeout_seconds for s in old_services} == {60}
        for service in old_services:
            for name in (
                "begin",
                "submit",
                "observe",
                "transport",
                "credentials",
                "budget",
            ):
                try:
                    getattr(service, name)
                except ValueError:
                    pass
                else:
                    raise AssertionError(
                        "historical invocation capability exposed: " + name
                    )
        if leaf.principal != "human:demo323-approver":
            assert (
                child.historical_chain.root.experience.policy_digest
                != chain.root.experience.policy_digest
            )
            assert (
                child.historical_chain.leaf.experiencePolicy.model_dump(mode="json")
                == next(r for r in leaves if r["principal"] == leaf.principal)[
                    "experiencePolicy"
                ]
            )
    assert all(Path(path).read_bytes() == raw for path, raw in old_bytes.items())
    with newest.service.budget._connection() as c:
        held = e.combined_budget.held
        assert (
            c.execute(
                "SELECT 1 FROM draft_provider_budget.reservations "
                "WHERE reservation_id=%s",
                (held,),
            ).fetchone()
            is not None
        )
        assert (
            c.execute(
                "SELECT 1 FROM draft_provider_budget.settlements "
                "WHERE reservation_id=%s",
                (held,),
            ).fetchone()
            is None
        )

    assert _ResponsesHandler.requests == []
