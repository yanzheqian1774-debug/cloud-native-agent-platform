# ruff: noqa: E501 -- Exact synthetic owner setup SQL.
"""Isolated existing owners, explicit synthetic authority setup; no provider."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as NS

from agent_console.authority_contracts import (
    AuthorityScope,
    ExactGrant,
    GrantDecision,
    GrantId,
    GrantRequest,
    GrantRequestStatus,
)
from agent_console.authority_postgres import PostgresAuthorityRepository
from agent_console.catalogue_dialogue_composition import (
    parse_registered_profile,
    policy_digest,
)
from agent_console.context_call_admission import request_row
from agent_console.draft_assistance_bootstrap import _profile
from agent_console.draft_provider_budget_postgres import (
    PostgresProviderCallBudget,
    _digest,
)
from agent_console.grant_administration_application import GenerationAuthorizationReader
from agent_console.model_binding_resolution import ExactModelBinding
from agent_console.model_governance import (
    InvocationLimit,
    ModelConnectionProfileRevision,
    ModelDefinition,
    ModelEndpointRevision,
    ModelLifecycleAction,
    ModelProviderRevision,
    ModelRevision,
    ModelScope,
    SecretReference,
)
from agent_console.model_governance_authorization import (
    ModelManagementOperation,
    model_management_grant,
    model_revision_grant,
)
from agent_console.model_governance_postgres import PostgresModelGovernanceRepository
from agent_console.model_policy_approval import ExactModel
from agent_console.model_policy_approval_postgres import (
    ModelPolicyPublicationOwner,
)
from agent_console.model_policy_approval_postgres import (
    migrate as migrate_publication,
)
from agent_console.provider_budget_allowance import prepare as prepare_allowance
from agent_console.provider_budget_extension import (
    activate,
)
from agent_console.provider_budget_extension import (
    prepare as prepare_extension,
)
from agent_console.provider_profile_pricing import prepare_revision
from agent_console.task_delegation import configured_limits
from psycopg.types.json import Jsonb
from test_model_authorization_postgres import activate_authority
from test_model_governance_postgres import fact
from test_model_policy_approval import verification_files
from test_openai_responses_draft_adapter import _real_runtime_document

M = Path(__file__).parents[1] / "migrations"


def pin(directory, name, value):
    p = directory / name
    p.write_text(json.dumps(value))
    p.chmod(0o600)
    return dict(path=str(p), sha256=sha256(p.read_bytes()).hexdigest())


def setup(
    url,
    tmp,
    fixture_request,
    *,
    normal_env=None,
    tls=None,
    namespace="tenant-a",
    domain="quality",
    subject="human:alice",
    planning_root=False,
    extra_context_roots=None,
    source_model9=False,
    authorization_digest="a" * 64,
):
    now = datetime.now(UTC)
    expiry = now + timedelta(hours=1)
    if normal_env:
        namespace = normal_env.context.scope.tenant_id
        domain = normal_env.context.scope.security_domain
        subject = normal_env.context.principal_id
    scope = ModelScope(namespace, domain)
    input_price, output_price = (
        (2000000, 10000000) if normal_env or source_model9 else (1000000, 1000000)
    )
    models = PostgresModelGovernanceRepository(
        url, migration_path=M / "0019_model_governance.sql"
    )
    fixture_request.addfinalizer(models.close)
    models.migrate()
    migrate_publication(models)
    model_id = (
        "model:f3-conversation-experience:20261112" if source_model9 else "model-1"
    )
    definition = ModelDefinition(
        scope, model_id, "team:fixture", "operator:synthetic-fixture", now
    )
    old_provider = ModelProviderRevision(
        scope,
        "provider-1",
        "provider-v4",
        "openai-responses-draft",
        "v4-structured-conversation",
        ("CHAT",),
        "operator:synthetic-fixture",
        now,
    )
    new_provider = replace(
        old_provider,
        revision_id="provider-v5",
        adapter_contract_revision_id="v5-catalogue-dialogue",
        digest="",
    )
    endpoint = ModelEndpointRevision(
        scope,
        "endpoint-1",
        "endpoint-revision-1",
        f"https://127.0.0.1:{tls[0].server_port}/v1/responses"
        if tls
        else "https://provider.example/v1/responses",
        "fixture",
        ("HTTPS",),
        "operator:synthetic-fixture",
        now,
    )
    connection = ModelConnectionProfileRevision(
        scope,
        "connection-profile-1",
        "connection-profile-revision-1",
        endpoint.identity,
        SecretReference("secret-reference:mock-319", "v1"),
        5,
        60,
        "operator:synthetic-fixture",
        now,
    )
    old_model = ModelRevision(
        scope,
        model_id,
        "model-revision:f3-structured-question:v1:20261114-r1"
        if source_model9
        else "model-old",
        8 if source_model9 else 1,
        "fixture-bytecap-history-7" if source_model9 else None,
        old_provider.identity,
        endpoint.identity,
        connection.identity,
        "gpt-6.1-sol",
        ("OPENAI_RESPONSES_V1",),
        ("CHAT", "STRUCTURED_OUTPUT"),
        (
            InvocationLimit("max_input_tokens", 65536, "tokens"),
            InvocationLimit("max_output_tokens", 8192, "tokens"),
        ),
        "operator:synthetic-fixture",
        now,
    )
    new_model = replace(
        old_model,
        revision_id="model-revision:f3-natural-dialogue:v1:20261129-r1"
        if source_model9
        else "model-new",
        revision=9 if source_model9 else 2,
        predecessor_revision_id=old_model.revision_id,
        provider=new_provider.identity,
        digest="",
    )
    models.create(definition)
    for p in (old_provider, new_provider):
        models.add_provider_revision(p)
    models.add_endpoint_revision(endpoint)
    models.add_connection_profile_revision(connection)
    if source_model9:
        # Synthetic normal-owner lineage through7; not imported Main history.
        for ordinal in range(1, 8):
            models.add_revision(
                replace(
                    old_model,
                    revision_id=f"fixture-bytecap-history-{ordinal}",
                    revision=ordinal,
                    predecessor_revision_id=f"fixture-bytecap-history-{ordinal - 1}"
                    if ordinal > 1
                    else None,
                    digest="",
                )
            )
    for m in (old_model, new_model):
        models.add_revision(m)
    # Original published legacy baseline is synthetic fixture history, not a real review claim.
    for n, action in enumerate(
        (
            ModelLifecycleAction.VALIDATED,
            ModelLifecycleAction.HUMAN_REVIEWED,
            ModelLifecycleAction.PUBLISHED,
        ),
        1,
    ):
        models.append_fact(fact(old_model, n, action))
    models.append_fact(fact(new_model, 1, ModelLifecycleAction.VALIDATED))

    def runtime(model, provider, revision, profile_revision, profile_digest, root=None):
        v = _real_runtime_document(
            tls[0] if tls else NS(server_port=1), tls[1] if tls else tmp / "unused", tmp
        )
        v.update(
            executionClass="REAL_PROVIDER",
            responsesUrl=endpoint.normalized_address_reference,
            nativeModelId="gpt-6.1-sol",
            maximumInputTokens=65536,
            maximumOutputTokens=8192,
            totalTimeoutSeconds=60,
            connectTimeoutSeconds=5,
            readTimeoutSeconds=55,
            tls={"caFile": str(tls[1]) if tls else None},
            scope=dict(namespace=scope.namespace, securityDomain=scope.security_domain),
            profileRevisionId=profile_revision,
            profileDigest=profile_digest,
            outputSchemaVersion="conversation-understanding-wire.v4",
            policyDigest=__import__(
                "agent_console.draft_assistance_policy", fromlist=["policy_for"]
            )
            .policy_for(
                "v4-structured-conversation", "conversation-understanding-wire.v4"
            )
            .digest,
        )
        v["model"] = dict(
            id=model.model_id, revisionId=model.revision_id, digest=model.digest
        )
        v["provider"] = dict(
            id=provider.provider_id,
            revisionId=provider.revision_id,
            digest=provider.digest,
        )
        v["endpoint"] = dict(
            id=endpoint.endpoint_id,
            revisionId=endpoint.revision_id,
            digest=endpoint.digest,
        )
        v["connectionProfile"] = dict(
            id=connection.profile_id,
            revisionId=connection.revision_id,
            digest=connection.digest,
        )
        v["adapter"]["revision"] = revision
        v["budget"].update(
            ledgerId="ledger:f3-main-experience:20261112"
            if normal_env
            else "original-ledger",
            callCap=20,
            totalCostCapMicrousd=1000000,
            inputPriceMicrousdPerMillionTokens=input_price,
            outputPriceMicrousdPerMillionTokens=output_price,
        )
        if root:
            v["budget"].update(
                allowanceId="original-allowance", profilePricingRootDigest=root
            )
        if revision == "v5-catalogue-dialogue":
            v.update(
                outputSchemaVersion="conversation-understanding-wire.v5-dialogue",
                policyDigest=policy_digest(),
            )
        return v

    bootstrap = runtime(
        old_model, old_provider, "v4-structured-conversation", "root-profile", "0" * 64
    )
    initial_profile, _, _, _ = _profile(bootstrap)
    original = PostgresProviderCallBudget(
        url,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=initial_profile,
        ledger_id="ledger:f3-main-experience:20261112"
        if normal_env
        else "original-ledger",
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=input_price,
        output_price_microusd_per_million_tokens=output_price,
    )
    fixture_request.addfinalizer(original.close)
    original.migrate_and_configure()
    with original._connection() as c:
        root = c.execute(
            "SELECT record FROM draft_provider_budget.policies"
        ).fetchone()["record"]
    allowance = prepare_allowance(
        original,
        dict(
            schemaVersion="provider-budget-allowance.v1",
            allowanceId="original-allowance",
            ledgerId=original.ledger_id,
            namespace=scope.namespace,
            securityDomain=scope.security_domain,
            rootPolicyDigest=_digest(root),
            authorizationDigest=authorization_digest,
            callCap=100,
            totalCostCapMicrousd=10000000,
            notBefore=(now - timedelta(seconds=1)).isoformat(),
            expiresAt=expiry.isoformat(),
            externalWrites=False,
        ),
    )
    original.allowance_id = allowance["allowanceId"]
    old_runtime = runtime(
        old_model,
        old_provider,
        "v4-structured-conversation",
        "old-profile",
        "1" * 64,
        _digest(root),
    )
    new_runtime = runtime(
        new_model,
        new_provider,
        "v5-catalogue-dialogue",
        "new-profile",
        "2" * 64,
        _digest(root),
    )
    old_profile, _, old_cfg, _ = _profile(old_runtime)
    new_profile, _, new_cfg, _ = parse_registered_profile(new_runtime)
    calculation = NS(
        allowance_id=None,
        ledger_id=original.ledger_id,
        call_cap=100,
        total_cost_cap_microusd=10000000,
    )
    old_limits = configured_limits(old_profile, old_cfg, calculation)
    new_limits = configured_limits(new_profile, new_cfg, calculation)
    planning_runtime = planning_limits = None
    if planning_root:
        from agent_console.plan_suggestion_policy import POLICY_DIGEST

        pp = replace(
            old_provider,
            revision_id="provider-native",
            adapter_contract_revision_id="v1",
            digest="",
        )
        pm = replace(
            old_model,
            model_id="model-native",
            revision_id="native-model-1",
            revision=1,
            predecessor_revision_id=None,
            provider=pp.identity,
            provider_native_model_id="gpt-fixture",
            digest="",
        )
        models.create(replace(definition, model_id=pm.model_id))
        models.add_provider_revision(pp)
        models.add_revision(pm)
        for ordinal, action in enumerate(
            (
                ModelLifecycleAction.VALIDATED,
                ModelLifecycleAction.HUMAN_REVIEWED,
                ModelLifecycleAction.PUBLISHED,
            ),
            1,
        ):
            models.append_fact(fact(pm, ordinal, action))
        planning_runtime = runtime(
            pm, pp, "v1", "native-profile", "8" * 64, _digest(root)
        )
        planning_runtime.update(
            schemaVersion="planning-runtime.v1",
            targetFormatVersion="plan-suggestion-target.v1",
            outputSchemaVersion="plan-suggestion-output.v1",
            policyDigest=POLICY_DIGEST,
            realCallsEnabled=True,
            nativeModelId="gpt-fixture",
        )
        planning_profile, _, planning_cfg, _ = _profile(planning_runtime, planning=True)
        planning_limits = configured_limits(
            planning_profile, planning_cfg, calculation, planning=True
        )
    authpin = pin(
        tmp,
        "extension-authorization.json",
        {"original": "200/$20 only, controlled fixture"},
    )
    ext = dict(
        schemaVersion="provider-budget-extension.v1",
        extensionId="original-extension",
        namespace=scope.namespace,
        securityDomain=scope.security_domain,
        ledgerId=original.ledger_id,
        allowanceId=original.allowance_id,
        allowanceDigest=_digest(allowance),
        rootPolicyDigest=_digest(root),
        authorizationEvidenceDigest=authpin["sha256"],
        predecessorExtensionId=None,
        previousCallCap=100,
        previousCostCapMicrousd=10000000,
        additionalCalls=100,
        additionalCostMicrousd=10000000,
        callCap=200,
        totalCostCapMicrousd=20000000,
        notBefore=now.isoformat(),
        expiresAt=expiry.isoformat(),
        contextBases=[
            dict(
                subjectId=subject,
                authorizationDigest=authorization_digest,
                configurationDigest=_digest(old_limits),
            )
        ],
        externalWrites=False,
    )
    if planning_root:
        ext["contextBases"].append(
            dict(
                subjectId=subject,
                authorizationDigest=authorization_digest,
                configurationDigest=_digest(planning_limits),
            )
        )
    extra_roots = ()
    if extra_context_roots is not None:
        extra_roots = tuple(
            extra_context_roots(
                NS(
                    models=models,
                    old_model=old_model,
                    old_provider=old_provider,
                    runtime=runtime,
                    root_digest=_digest(root),
                    scope=scope,
                    subject=subject,
                    authorization_digest=authorization_digest,
                )
            )
        )
        ext["contextBases"].extend(
            dict(
                subjectId=subject,
                authorizationDigest=authorization_digest,
                configurationDigest=_digest(item.limits),
            )
            for item in extra_roots
        )
    saved = prepare_extension(original, ext)
    selection = dict(
        schemaVersion="provider-budget-extension-selection.v1",
        namespace=scope.namespace,
        securityDomain=scope.security_domain,
        ledgerId=original.ledger_id,
        allowanceId=original.allowance_id,
        extensionId=ext["extensionId"],
        extensionDigest=_digest(saved),
        authorizationEvidenceDigest=authpin["sha256"],
    )
    original.budget_extension = selection
    activate(original, "original-activation")
    current = PostgresProviderCallBudget(
        url,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=new_profile,
        ledger_id=original.ledger_id,
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=input_price,
        output_price_microusd_per_million_tokens=output_price,
        allowance_id=original.allowance_id,
        profile_pricing_root_digest=_digest(root),
    )
    fixture_request.addfinalizer(current.close)
    current.budget_extension = selection
    current.delegation_configuration = new_limits
    with current._connection() as c:
        prepare_revision(c, current)
    current.migrate_and_configure()
    if normal_env:
        authority = normal_env.repo
        generation = normal_env.admission.delegation.grants.generation
        context = normal_env.context
    else:
        authority = PostgresAuthorityRepository(
            url, migration_path=M / "0018_browser_session_grant_authority.sql"
        )
        fixture_request.addfinalizer(authority.close)
        authority.migrate()
        generation, context = activate_authority(
            authority,
            AuthorityScope(scope.namespace, scope.security_domain),
            ExactGrant("MODEL_GOVERNANCE", "READ_MODEL", "model:catalog"),
            now=now - timedelta(seconds=1),
            principal_id=subject,
        )
    exact = ExactModel(
        modelId=new_model.model_id,
        revisionId=new_model.revision_id,
        digest=new_model.digest,
    )
    grants = (
        model_management_grant(
            ModelManagementOperation.PUBLISH, exact.modelId, exact.revisionId
        ),
        model_revision_grant(
            ExactModelBinding(exact.modelId, exact.revisionId, exact.digest)
        ),
    )
    request = GrantRequest(
        "publication-request",
        context.principal_id,
        context.scope,
        grants,
        "MODEL_PUBLICATION",
        GrantRequestStatus.PENDING,
        now,
    )
    authority.submit_request(
        request,
        actor_id=context.principal_id,
        idempotency_key="request",
        payload_digest="1" * 64,
        target_validation=lambda _: True,
        recovery_epoch=1,
    )
    authority.decide_request(
        GrantDecision(
            "publication-decision",
            request.request_id,
            "human:admin",
            "meta-admin",
            True,
            "ASSIGNED_DUTY",
            "TICKET",
            "2" * 64,
            "policy-issued",
            "test",
            now,
        ),
        grants=tuple(
            (GrantId("grant-" + str(i)), g, now - timedelta(seconds=1), expiry)
            for i, g in enumerate(grants)
        ),
        expected_status=GrantRequestStatus.PENDING,
        idempotency_key="decision",
        payload_digest="3" * 64,
        recovery_epoch=1,
    )
    auth = GenerationAuthorizationReader(
        generation, authority, authority, recovery_epoch=1
    )
    standing = pin(
        tmp,
        "standing.json",
        dict(
            doesNotAssertIndividualReview=True,
            budgetIncreaseAuthorized=False,
            externalBusinessWritesAuthorized=False,
            noExpiryExtension=True,
            thisStageSubject=context.principal_id,
        ),
    )
    source = pin(tmp, "source.json", dict(scope="synthetic controlled scope only"))
    proof = verification_files(
        lambda name, value: pin(tmp, name, value),
        model=new_model.digest,
        profile=new_model.connection_profile.digest,
        provider=dict(
            providerId=new_provider.provider_id,
            revisionId=new_provider.revision_id,
            digest=new_provider.digest,
            adapterContractId=new_provider.adapter_contract_id,
            adapterContractRevisionId=new_provider.adapter_contract_revision_id,
        ),
        standing=standing,
        source=source,
    )
    verified = json.loads(Path(proof["codeVerification"]["path"]).read_text())
    verified["runtimeProfileDigest"] = new_profile.profile_digest
    proof["codeVerification"] = pin(tmp, "verification-final.json", verified)
    evidence = pin(
        tmp,
        "candidate-evidence.json",
        dict(
            modelDigest=new_model.digest,
            profileDigest=new_model.connection_profile.digest,
            adapterDigest="d" * 64,
            schemaDigest=proof["schemaDigest"],
            sourcePolicyDigest=source["sha256"],
            codeVerificationDigest=proof["codeVerification"]["sha256"],
            validationState="PASSED",
            externalWrites=False,
        ),
    )
    policy = dict(
        schemaVersion="model-standing-publication.v2",
        enabled=True,
        policyId="fixture-publication",
        policyVersion="1",
        namespace=scope.namespace,
        securityDomain=scope.security_domain,
        publisherId=context.principal_id,
        nativeModel="gpt-6.1-sol",
        purpose="F3_ORIGINAL_CONVERSATION_CLOSURE",
        baseline=dict(
            modelId=old_model.model_id,
            revisionId=old_model.revision_id,
            digest=old_model.digest,
        ),
        candidate=exact.model_dump(),
        profileDigest=new_model.connection_profile.digest,
        adapterDigest="d" * 64,
        **proof,
        standingAuthorization=standing,
        candidateEvidence=evidence,
        sourcePolicy=source,
        ledgerId=current.ledger_id,
        allowanceId=current.allowance_id,
        allowanceDigest=_digest(allowance),
        cumulativeCallCap=200,
        cumulativeCostMicrousd=20000000,
        expiresAt=expiry.isoformat(),
        externalWrites=False,
        budgetExtension=dict(
            selector=pin(tmp, "selector.json", selection),
            authorizationEvidence=authpin,
            activationCommandId="original-activation",
            selection=selection,
        ),
    )
    publication_pin = pin(tmp, "publication-policy.json", policy)
    publisher = ModelPolicyPublicationOwner(models, auth, publication_pin["path"])
    published = publisher.publish(context, exact, "publish-original-v5", 1)
    with current._connection() as c:
        activation = c.execute(
            "SELECT command_id,digest FROM draft_provider_budget.extension_activations"
        ).fetchone()
    command = dict(
        schemaVersion="provider-budget-context-adoption-command.v1",
        commandId="exact-old-to-new",
        selection=selection,
        activationCommandId=activation["command_id"],
        activationDigest=activation["digest"],
        subjectId=context.principal_id,
        authorizationDigest=authorization_digest,
        oldConfiguration=old_limits,
        newConfiguration=new_limits,
        originalAuthorizationEvidence=authpin,
        standingAuthorization=standing,
        oldRuntime=pin(tmp, "old-runtime.json", old_runtime),
        newRuntime=pin(tmp, "new-runtime.json", new_runtime),
        codeVerification=proof["codeVerification"],
        publicationDecisionId=published["decisionId"],
        publicationDecisionDigest=__import__(
            "agent_console.model_policy_approval", fromlist=["digest"]
        ).digest(published),
        expiresAt=expiry.isoformat(),
        externalWrites=False,
    )
    # Explicit synthetic context fixtures; original active/quote/reserve guards still run.
    with authority.connection_scope() as c:
        for n in (23, 28, 29, 30) if normal_env else (23, 28, 29, 30, 36, 37):
            c.execute(next(M.glob(f"{n:04d}_*.sql")).read_text())
        if normal_env is None:
            c.execute(
                "INSERT INTO browser_identity.local_accounts VALUES(%s,%s,%s,%s,%s,%s,1,%s)",
                (
                    "fixture-account",
                    "fixture-user",
                    context.principal_id,
                    scope.namespace,
                    scope.security_domain,
                    "ENABLED",
                    now,
                ),
            )

    def invocation(number, *, created_at=None):
        cid = "context:" + str(number)
        iid = "invocation:" + str(number)
        created = created_at or datetime.now(UTC)
        record = dict(
            configuration=new_limits,
            authorization_digest=authorization_digest,
            budget_allowance_id=current.allowance_id,
            experience_policy_digest="f" * 64,
        )
        with authority.connection_scope() as c:
            c.execute(
                "INSERT INTO "
                "authorization_admin.context_call_requests(context_id,tenant_id,security_domain,subject_id,account_id,account_revision,first_invocation_id,record,digest,created_at) VALUES(%s,%s,%s,%s,%s,1,%s,%s,%s,%s)",
                (
                    cid,
                    scope.namespace,
                    scope.security_domain,
                    context.principal_id,
                    "fixture-account",
                    iid,
                    Jsonb(record),
                    _digest(record),
                    created,
                ),
            )
            decision = dict(request=record, fixture="SYNTHETIC_CONTEXT_ONLY")
            c.execute(
                "INSERT INTO "
                "authorization_admin.context_call_decisions VALUES(%s,%s,1,%s,%s,%s,1,%s,%s,%s,%s,%s)",
                (
                    "admission:" + str(number),
                    cid,
                    "policy:synthetic-fixture",
                    context.principal_id,
                    generation.generation,
                    "key:" + str(number),
                    _digest(decision),
                    Jsonb(decision),
                    created,
                    expiry,
                ),
            )
        return NS(
            scope=new_profile.scope,
            profile_revision_id=new_profile.profile_revision_id,
            invocation_id=iid,
            context_id=cid,
            initiating_principal_id=context.principal_id,
        )

    return NS(
        original=original,
        current=current,
        models=models,
        authority=authority,
        command=command,
        selection=selection,
        extension=saved,
        activation=activation,
        context=context,
        generation=generation,
        new_limits=new_limits,
        old_limits=old_limits,
        extra_roots=extra_roots,
        planning_runtime=planning_runtime,
        planning_limits=planning_limits,
        invocation=invocation,
        request_row=request_row,
        published=published,
        scope=scope,
        close=lambda: [x.close() for x in (current, original, models, authority)],
    )
