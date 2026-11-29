"""Isolated normal startup; no replacement authority, BFF or subject owner factory."""

import inspect
import json
from datetime import UTC, datetime
from pathlib import Path

from agent_console.authority_configuration import (
    OWNER_RESOURCE_PREFIXES,
    AuthorityRuntimeConfiguration,
    StaticAuthorityLoader,
)
from agent_console.authority_foundation import initialize_authority_generation
from agent_console.business_plan_postgres import PostgresProblemPlanUnitOfWork
from agent_console.business_problem_application import BusinessProblemApplication
from agent_console.business_problem_postgres import PostgresBusinessProblemRepository
from agent_console.digital_employee_definition_postgres import (
    PostgresEmployeeDefinitionRepository,
)
from agent_console.digital_employee_postgres import PostgresDigitalEmployeeRepository
from agent_console.execution_postgres import PostgresExecutionAuthorityRepository
from agent_console.governed_execution_ownership import execution_database_fingerprint
from agent_console.prepared_native_coordinator import PreparedNativeCoordinator
from agent_console.test_subject_identity import TEST_SUBJECTS
from agent_console.workbench_bootstrap import build_workbench_composition
from budget_context_adoption_fixture import M, pin
from test_local_accounts_postgres import login
from test_openai_responses_draft_adapter import _ResponsesHandler


def generation_document(g):
    """Publish fixture generation2 through the real repository, not a fake digest."""
    return dict(
        schemaVersion="static-authority-generation.v1",
        generation=g.generation + 1,
        policyVersion=g.policy_version,
        auditSource="isolated-cold-start-owner-test",
        credentials=[
            dict(
                credentialId=str(v.credential_id),
                credentialSha256=v.credential_sha256,
                principalId=v.principal_id,
                tenantId=v.scope.tenant_id,
                securityDomain=v.scope.security_domain,
                expiresAt=v.expires_at.isoformat(),
                authenticationSource=v.authentication_source.value,
                grants=[
                    dict(
                        owner=s.grant.owner,
                        action=s.grant.action,
                        resource=s.grant.exact_resource,
                        source=s.source.value,
                    )
                    for s in v.grants
                ],
            )
            for v in g.credentials
        ],
        requestability=[
            dict(
                owner=r.owner,
                action=r.action,
                resourcePrefix=OWNER_RESOURCE_PREFIXES[r.owner],
                purpose=r.purpose,
            )
            for r in g.requestability
        ],
        credentialRevocationTombstones=[],
        staticGrantRevocationTombstones=[],
        localAccounts=[
            dict(username=a.username, grantSourceCredentialId=str(a.grant_source_id))
            for a in g.local_accounts
        ],
    )


def cold_start(
    e,
    setup,
    group,
    services,
    planning_runtime,
    read_policy,
    funding_pin,
    leaves,
    tmp,
    monkeypatch,
    request,
):
    template = group.service
    template_authorization = template.authorization
    # Earlier synthetic metadata setup legitimately used generation1. Cold-start
    # generation2 is a real new canonical file+repository activation; it does not
    # rewrite generation1, any invocation, grant, budget fact or historical proof.
    parse = StaticAuthorityLoader._parse
    original = inspect.getclosurevars(parse).nonlocals.get("parse", parse)
    monkeypatch.setattr(StaticAuthorityLoader, "_parse", staticmethod(original))
    document = generation_document(e.admission.delegation.grants.generation)
    document["requestability"] = list(
        {json.dumps(r, sort_keys=True): r for r in document["requestability"]}.values()
    )
    gp = pin(tmp, "cold-generation.json", document)
    g = StaticAuthorityLoader.load(Path(gp["path"]), expected_digest=gp["sha256"])
    e.repo.activate_generation(
        g.generation,
        g.digest,
        1,
        operator_id="operator:isolated-cold-start",
        revoked_credentials=(),
        now=datetime.now(UTC),
    )
    csrf = tmp / "cold-csrf.key"
    continuation = tmp / "cold-continuation.key"
    for path in (csrf, continuation):
        path.write_bytes(b"isolated-cold-start-key-32-bytes!!")
        path.chmod(0o600)
    config = dict(
        schemaVersion="authority-foundation-runtime.v1",
        databaseUrl=e.repo.pool.conninfo,
        migrationPath=str(M / "0018_browser_session_grant_authority.sql"),
        generationPath=gp["path"],
        generationDigest=gp["sha256"],
        csrfSigningKeyPath=str(csrf),
        continuationSigningKeyPath=str(continuation),
        recoveryControlPath=str(tmp / "cold-control.json"),
        databaseFingerprint=execution_database_fingerprint(e.repo.pool.conninfo),
        operatorId="operator:isolated-cold-start",
    )
    runtime_pin = pin(tmp, "cold-authority-runtime.json", config)
    initialize_authority_generation(
        AuthorityRuntimeConfiguration.from_mapping(config),
        control_epoch=1,
        recovery_epoch=1,
        now=datetime.now(UTC),
    )
    problems = PostgresBusinessProblemRepository(
        e.repo.pool.conninfo,
        migration_path=M / "0013_business_problem_authority.sql",
        creator_receipt_migration_path=M / "0020_business_problem_creator_receipt.sql",
    )
    problems.migrate()
    request.addfinalizer(problems.pool.close)
    execution = PostgresExecutionAuthorityRepository(
        e.repo.pool.conninfo, migration_path=M / "0008_execution_runtime_authority.sql"
    )
    execution.migrate()
    request.addfinalizer(execution.pool.close)
    employees = PostgresEmployeeDefinitionRepository(execution)
    digital = PostgresDigitalEmployeeRepository(execution)
    problem_app = BusinessProblemApplication(
        PostgresProblemPlanUnitOfWork(problems, None), None, None, employees, digital
    )
    reviewer = next(x for x in leaves if x["principal"] == "human:demo323-approver")
    read_pin = pin(tmp, "cold-test-read.json", read_policy.model_dump(mode="json"))
    env = {
        "TEST_RESOURCE_READ_POLICY": read_pin["path"],
        "PRIVATE_CONVERSATIONS_ENABLED": "true",
        "CONTEXT_CALL_ADMISSION_ENABLED": "true",
        "F3_CONVERSATION_PLANNING_ENABLED": "true",
        "F3_CONVERSATION_EXPERIENCE_POLICY": funding_pin["path"],
        "F3_CONVERSATION_RELATION_POLICY": reviewer["phasePolicies"]["RELATION"][
            "path"
        ],
        "F3_UNDERSTANDING_ADOPTION_POLICY": reviewer["phasePolicies"]["ADOPTION"][
            "path"
        ],
        "F3_UNDERSTANDING_SOURCE_ADOPTION_POLICY": reviewer["phasePolicies"][
            "SOURCE_ADOPTION"
        ]["path"],
        "F3_TYPED_QUESTION_ANSWER_POLICY": reviewer["phasePolicies"]["TYPED_ANSWER"][
            "path"
        ],
        "F3_STRUCTURED_UNDERSTANDING_POLICY": reviewer["phasePolicies"]["STRUCTURED"][
            "path"
        ],
        "OWNED_BUSINESS_ADMISSION_POLICY": reviewer["ownedBusinessPolicy"]["path"],
        "OWNED_BUSINESS_RETAINED_HISTORY_POLICIES": "[]",
    }
    automation = dict(
        schemaVersion="resource-preparation-policy.v1",
        policyId="isolated-cold-start",
        policyVersion="1",
        issuer=read_policy.issuer,
        credentialPath=str(read_policy.credentialPath),
        kubeconfigPath=str(tmp / "unused-kube"),
        kubeContext="isolated-not-called",
        enabled=True,
        workScopes=[],
    )
    env["RESOURCE_PREPARATION_POLICY"] = pin(
        tmp, "cold-resource-policy.json", automation
    )["path"]
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    composition = build_workbench_composition(
        runtime_configuration_path=Path(runtime_pin["path"]),
        allowed_host="testserver",
        allowed_origin="https://testserver",
        owner_database_url=e.repo.pool.conninfo,
        agent_database_url=e.repo.pool.conninfo,
        business_problems=problem_app,
        agent_definitions=e.consumer_services["agent"].repository,
        employee_definitions=employees,
        digital_employees=digital,
        draft_assistance=services["ROOT"],
        conversation_routing=services["RELATION"],
        conversation_adoption=services["ADOPTION"],
        conversation_source_adoption=services["SOURCE_ADOPTION"],
        conversation_typed_answers=services["TYPED_ANSWER"],
        conversation_structured_understanding=services["STRUCTURED"],
        catalogue_dialogue_composition=group,
        planning_v2_enabled=True,
        planning_invocations=planning_runtime.dependencies,
        prepared_execution_coordinator=PreparedNativeCoordinator(execution),
        prepared_resource_services=e.consumer_services,
    )
    request.addfinalizer(composition.close)
    assert (
        composition.foundation.generation_controller.barrier.snapshot.digest
        == gp["sha256"]
    )
    registry = composition.application.state.test_subject_services
    assert set(registry.leaves) == set(TEST_SUBJECTS)
    for actor, account in TEST_SUBJECTS.items():
        secret = login(
            composition.foundation.sessions, account.removeprefix("local-account:")
        )
        _, ctx = composition.foundation.sessions.authenticate_session(secret.value)
        assert ctx.principal_id == actor
        assert registry.for_context(ctx).principal == actor
    assert not _ResponsesHandler.requests

    assert group.service is registry.leaves["human:demo323-approver"].current
    assert group.service.profile == template.profile
    assert group.service.transport.configuration == template.transport.configuration
    assert group.service.budget.pool is template.budget.pool
    assert group.service.budget is not template.budget
    assert template.authorization is template_authorization
    return composition
