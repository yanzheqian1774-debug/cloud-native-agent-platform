"""Isolated real owners and synthetic registered descriptors, never deployment facts."""

import copy
import hashlib
import json
from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

from agent_console.authority_configuration import (
    CredentialConfiguration,
    RequestabilityRule,
    StaticGrant,
)
from agent_console.authority_contracts import CredentialId, ExactGrant, GrantSource
from agent_console.catalogue_multisource_adapter import (
    MultisourceCredentialResolver,
    MultisourceUnderstandingTransport,
)
from agent_console.catalogue_multisource_protocol import (
    REVISION,
    WIRE,
    MultisourcePurposePolicy,
)
from agent_console.catalogue_multisource_runtime import CatalogueMultisourceComposition
from agent_console.draft_assistance_authorization import (
    GrantAdministrationDraftAuthorization,
)
from agent_console.draft_provider_budget_postgres import (
    PostgresProviderCallBudget,
    _digest,
)
from agent_console.openai_responses_draft_adapter import (
    ExactFileOpenAICredentialResolver,
)
from agent_console.provider_profile_pricing import prepare_revision
from agent_console.task_delegation import configured_limits
from agent_console.test_resource_read_policy import TestReadPolicy
from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization
from agent_console.workbench_prepared_resources import (
    PreparedResourceTargets,
    reference,
)
from test_catalogue_dialogue_integration import (
    MIGRATIONS,
    real_configuration,
)
from test_openai_responses_draft_adapter import _real_runtime_document


def authority(e, setup, *, goal_schema=True):
    e.context = e.reviewer
    e.sessions = setup[2]
    grants = e.admission.delegation.grants
    generation = replace(
        grants.generation,
        requestability=tuple(
            RequestabilityRule(*r)
            for r in (
                (
                    "DRAFT_ASSISTANCE",
                    "REQUEST_DRAFT_ASSISTANCE",
                    "draft-assistance:",
                    "PROBLEM_DRAFT_ASSISTANCE",
                ),
                (
                    "DRAFT_ASSISTANCE",
                    "READ_DRAFT_ASSISTANCE_INVOCATION",
                    "draft-assistance:",
                    "PROBLEM_DRAFT_ASSISTANCE",
                ),
                (
                    "DRAFT_ASSISTANCE",
                    "CANCEL_DRAFT_ASSISTANCE_INVOCATION",
                    "draft-assistance:",
                    "PROBLEM_DRAFT_ASSISTANCE",
                ),
                (
                    "MODEL_GOVERNANCE",
                    "INVOKE_MODEL",
                    "model:",
                    "PROBLEM_DRAFT_MODEL_INVOKE",
                ),
                ("KNOWLEDGE", "READ_RESOURCE", "knowledge:", "READONLY_WORK_EXECUTION"),
            )
        ),
    )
    grants._generation_provider = lambda: generation
    original = PreparedResourceTargets()

    def known(ctx, member, **kwargs):
        from agent_console.draft_assistance_authorization import (
            cancel_grant,
            model_grant,
            read_grant,
            request_grant,
        )
        from agent_console.draft_assistance_postgres import _invocation

        if member.owner == "KNOWLEDGE":
            return original.is_known_exact_target(ctx, member, **kwargs)
        with e.repo.connection_scope() as c:
            values = c.execute(
                "SELECT record FROM draft_assistance.invocation_versions"
            ).fetchall()
        return any(
            member in (request_grant(v), read_grant(v), cancel_grant(v), model_grant(v))
            for v in (_invocation(r["record"]) for r in values)
        )

    grants.target_validator = NS(is_known_exact_target=known)
    authorizer = WorkbenchOwnerAuthorization(
        NS(
            protected_request=lambda: nullcontext(grants.generation),
            readiness=NS(recovery_epoch=1),
        ),
        e.repo,
        setup[3],
    )
    e.draft.authorization = GrantAdministrationDraftAuthorization(grants, authorizer)
    e.draft.authorization.context_admission = e.admission
    with e.repo.connection_scope() as c:
        for name in (
            "0046_private_conversation.sql",
            "0047_conversation_action_facts.sql",
        ):
            c.execute((MIGRATIONS / name).read_text())
        if goal_schema:
            from agent_console.conversation_goal_slots import migrate as migrate_goals

            migrate_goals(c)
    return grants, authorizer


def descriptor(service, tmp_path, tls):
    server, cert, _ = tls
    p = service.profile
    c = service.transport.configuration
    b = service.budget
    d = _real_runtime_document(server, cert, tmp_path)
    d.update(
        scope=dict(namespace=p.scope.namespace, securityDomain=p.scope.security_domain),
        profileRevisionId=p.profile_revision_id,
        profileDigest=p.profile_digest,
        model=dict(
            id=p.binding.resource_id,
            revisionId=p.binding.revision_id,
            digest=p.binding.digest,
        ),
        adapter=dict(id=p.adapter_id, revision=p.adapter_revision),
        outputSchemaVersion=p.output_schema_version,
        targetFormatVersion=p.target_format_version,
        maximumInputBytes=p.maximum_input_bytes,
        maximumOutputTokens=p.maximum_output_tokens,
        totalTimeoutSeconds=p.total_timeout_seconds,
        policyDigest=__import__(
            "agent_console.catalogue_dialogue_composition", fromlist=["policy_digest"]
        ).policy_digest(),
        nativeModelId=c.native_model_id,
        maximumInputTokens=c.maximum_input_tokens,
        maximumResponseBytes=c.maximum_response_bytes,
        connectTimeoutSeconds=c.connect_timeout_seconds,
        readTimeoutSeconds=c.read_timeout_seconds,
        credential=dict(
            reference=c.credential_reference,
            version=c.credential_version,
            resolverId=c.credential_resolver_id,
            resolverRevision=c.credential_resolver_revision,
            file=str(c.credential_file),
        ),
    )
    for key, prefix in (
        ("provider", "provider"),
        ("endpoint", "endpoint"),
        ("connectionProfile", "connection_profile"),
    ):
        d[key] = dict(
            id=getattr(p, prefix + "_id"),
            revisionId=getattr(p, prefix + "_revision_id"),
            digest=getattr(p, prefix + "_digest"),
        )
    with b._connection() as connection:
        row = connection.execute(
            "SELECT record FROM draft_provider_budget.policies WHERE ledger_id=%s",
            (b.ledger_id,),
        ).fetchone()
    d["budget"].update(
        ledgerId=b.ledger_id,
        callCap=b.call_cap,
        totalCostCapMicrousd=b.total_cost_cap_microusd,
        inputPriceMicrousdPerMillionTokens=b.input_price,
        outputPriceMicrousdPerMillionTokens=b.output_price,
        allowanceId=b.allowance_id,
        profilePricingRootDigest=_digest(row["record"]),
    )
    path = tmp_path / "retained-v5-runtime.json"
    path.write_text(json.dumps(d))
    path.chmod(0o600)
    return path


def services(e, tmp_path, tls):
    previous, old, purpose, base, old_budget, admission = real_configuration(
        e, tmp_path, tls, input_limit=65536, output_limit=8192
    )
    old_path = tmp_path / "dialogue.json"
    runtime = descriptor(old, tmp_path, tls)
    profile = replace(
        old.profile,
        profile_revision_id="profile:isolated-multisource",
        profile_digest="6" * 64,
        adapter_revision=REVISION,
        output_schema_version=WIRE,
    )
    with base._connection() as c:
        root_record = c.execute(
            "SELECT record FROM draft_provider_budget.policies WHERE ledger_id=%s",
            (base.ledger_id,),
        ).fetchone()["record"]
    budget = PostgresProviderCallBudget(
        e.repo.pool.conninfo,
        migration_path=MIGRATIONS / "0024_draft_provider_budget.sql",
        profile=profile,
        ledger_id=base.ledger_id,
        call_cap=base.call_cap,
        total_cost_cap_microusd=base.total_cost_cap_microusd,
        input_price_microusd_per_million_tokens=base.input_price,
        output_price_microusd_per_million_tokens=base.output_price,
        profile_pricing_root_digest=_digest(root_record),
        allowance_id=base.allowance_id,
    )
    with base._connection() as c:
        prepare_revision(c, budget)
    budget.migrate_and_configure()
    service = copy.copy(old)
    service.profile = profile
    service.budget = budget
    service.transport = MultisourceUnderstandingTransport(old.transport.configuration)
    service.credentials = MultisourceCredentialResolver(
        ExactFileOpenAICredentialResolver(
            service.transport.configuration,
            expected_profile_revision_id=profile.profile_revision_id,
            expected_connection_profile_id=profile.connection_profile_id,
            expected_connection_profile_revision_id=profile.connection_profile_revision_id,
        )
    )
    new_purpose = MultisourcePurposePolicy(
        True,
        e.context.principal_id,
        e.context.scope.tenant_id,
        e.context.scope.security_domain,
        profile.profile_revision_id,
        profile.profile_digest,
        "e" * 64,
        purpose.expires_at,
    )
    policy = json.loads(old_path.read_text())
    policy.update(
        schemaVersion="f3-catalogue-multisource-admission.v1",
        scopeMode="INITIAL_AND_UNSTARTED_GOAL_MULTISOURCE",
        configuration=configured_limits(
            profile, service.transport.configuration, budget
        ),
        predecessorRoutingPolicyDigest=admission.experience.understanding_policy_digest,
        metadataPurpose={
            **asdict(new_purpose),
            "expires_at": new_purpose.expires_at.isoformat(),
        },
        metadataPurposeDigest=new_purpose.policy_digest,
        retainedReaders=[
            dict(
                runtimePath=str(runtime),
                runtimeSha256=hashlib.sha256(runtime.read_bytes()).hexdigest(),
                policyPath=str(old_path),
                policySha256=hashlib.sha256(old_path.read_bytes()).hexdigest(),
            )
        ],
    )
    path = tmp_path / "multisource.json"
    path.write_text(json.dumps(policy))
    path.chmod(0o600)
    binding = CatalogueMultisourceComposition(
        service,
        path,
        [NS(service=old, close=lambda: None)],
        allow_local_https_mock=True,
    )
    binding.before_routes(
        e.admission,
        previous,
        e.admission.delegation.grants,
        e.draft.authorization.owner_authorization,
        None,
        budget,
    )
    return previous, service, binding, (base, old_budget, budget)


def knowledge_policy(e, tmp_path, count=16):
    from agent_console.knowledge_lifecycle_service import KnowledgeLifecycleService
    from agent_console.knowledge_postgres import PostgresKnowledgeRepository
    from agent_console.resource_policy_contract import PolicyReview
    from test_native_document_tools import SOURCE

    store = PostgresKnowledgeRepository(
        e.repo.pool.conninfo,
        migration_path=MIGRATIONS / "0003_knowledge_operations.sql",
    )
    store.migrate()
    lifecycle = KnowledgeLifecycleService(store)
    scope = lifecycle.scope(e.context.scope.tenant_id, e.context.scope.security_domain)
    targets = []
    for i in range(count):
        value = lifecycle.create(
            scope,
            e.context.principal_id,
            f"Synthetic candidate {i}",
            dict(
                sourceId=f"synthetic:normal-multi:{i}",
                documentId=f"d{i}",
                provenance="synthetic:normal-owner-test",
                content=json.dumps(SOURCE),
            ),
        )["knowledge"]
        kid = value["knowledgeId"]
        value = lifecycle.validate(scope, kid, e.context.principal_id, 1)["knowledge"]
        h = value["revisions"][-1]["digest"]
        basis = PolicyReview(
            "synthetic:normal-fixture",
            "1",
            "a" * 64,
            "synthetic:isolated-policy",
            "service:fixture",
            e.context.principal_id,
            "b" * 64,
        )
        lifecycle.review(scope, kid, basis.issuer, 2, h, policy_basis=basis)
        value = lifecycle.publish(scope, kid, basis.issuer, 3, h)["knowledge"]
        targets.append(
            dict(
                owner="KNOWLEDGE",
                action="READ_RESOURCE",
                resource=reference("knowledge", kid, value["publishedRevisionId"]),
                digest=h,
                purpose="READONLY_WORK_EXECUTION",
            )
        )
    raw = "synthetic-only-exact-discovery-issuer"
    path = tmp_path / "discovery-issuer"
    path.write_text(raw)
    path.chmod(0o600)
    grants = e.admission.delegation.grants
    generation = grants.generation
    credential = CredentialConfiguration(
        CredentialId("multi-discovery"),
        hashlib.sha256(raw.encode()).hexdigest(),
        "service:multisource-discovery",
        e.context.scope,
        datetime.now(UTC) + timedelta(hours=1),
        GrantSource.SERVICE_ONLY,
        (
            StaticGrant(
                ExactGrant(
                    "GRANT_ADMIN",
                    "DECIDE",
                    "grant-scope:"
                    + e.context.scope.tenant_id
                    + ":"
                    + e.context.scope.security_domain,
                ),
                GrantSource.STATIC_META,
            ),
        ),
    )
    generation = replace(generation, credentials=(*generation.credentials, credential))
    grants._generation_provider = lambda: generation
    grants.authorization._generation_provider = lambda: grants.generation
    policy = TestReadPolicy(
        schemaVersion="test-resource-read-policy.v1",
        policyId="normal-multisource",
        policyVersion="1",
        enabled=True,
        tenant=e.context.scope.tenant_id,
        securityDomain=e.context.scope.security_domain,
        subjects=(e.context.principal_id,),
        issuer=credential.principal_id,
        credentialPath=path,
        expiresAt=datetime.now(UTC) + timedelta(minutes=15),
        grantTTLSeconds=300,
        targets=targets,
    )
    return (
        store,
        policy,
        NS(grants=grants, bound_app=lambda call: NS(scope=lambda p: scope)),
    )
