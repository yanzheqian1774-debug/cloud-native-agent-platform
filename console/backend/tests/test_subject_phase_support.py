"""Synthetic descriptors published by the real owner, not deployment publications."""

import copy
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS

from agent_console.authority_contracts import (
    GrantDecision,
    GrantId,
    GrantRequest,
    GrantRequestStatus,
)
from agent_console.draft_assistance_bootstrap import (
    _profile,
    build_draft_assistance_composition,
)
from agent_console.draft_assistance_policy import policy_for
from agent_console.draft_provider_budget_postgres import (
    PostgresProviderCallBudget,
)
from agent_console.grant_administration_application import GenerationAuthorizationReader
from agent_console.model_binding_resolution import ExactModelBinding
from agent_console.model_governance import ModelLifecycleAction
from agent_console.model_governance_authorization import (
    ModelManagementOperation,
    model_management_grant,
    model_revision_grant,
)
from agent_console.model_policy_approval import ExactModel
from agent_console.model_policy_approval_postgres import ModelPolicyPublicationOwner
from agent_console.provider_profile_pricing import prepare_revision
from agent_console.task_delegation import configured_limits
from budget_context_adoption_fixture import M, pin
from test_model_governance_postgres import fact
from test_model_policy_approval import verification_files

PHASE_REVISIONS = {
    "ROOT": ("v3-execution", "conversation-understanding-output.v3-execution"),
    "RELATION": ("v3-relation", "conversation-understanding-output.v3-relation"),
    "ADOPTION": (
        "v3-relation-adoption",
        "conversation-understanding-output.v3-relation-adoption",
    ),
    "SOURCE_ADOPTION": (
        "v3-relation-adoption-source",
        "conversation-understanding-output.v3-relation-adoption",
    ),
    "TYPED_ANSWER": (
        "v3-relation-adoption-source-answers",
        "conversation-understanding-output.v3-relation-adoption-answers",
    ),
}


def register_phase_descriptors(seed, *, start_ordinal=None):
    rows = []
    for ordinal, (kind, (revision, wire)) in enumerate(
        PHASE_REVISIONS.items(),
        max(10, seed.old_model.revision + 3, start_ordinal or 0),
    ):
        suffix = kind.lower()
        provider = replace(
            seed.old_provider,
            revision_id="provider-" + suffix,
            adapter_contract_revision_id=revision,
            digest="",
        )
        model = replace(
            seed.old_model,
            revision_id="model-" + suffix,
            predecessor_revision_id=seed.old_model.revision_id,
            provider=provider.identity,
            revision=ordinal,
            digest="",
        )
        seed.models.add_provider_revision(provider)
        seed.models.add_revision(model)
        seed.models.append_fact(fact(model, 1, ModelLifecycleAction.VALIDATED))
        runtime = seed.runtime(
            model,
            provider,
            "v4-structured-conversation",
            "profile-" + suffix,
            hashlib.sha256(kind.encode()).hexdigest(),
            seed.root_digest,
        )
        runtime["adapter"]["revision"] = revision
        runtime["outputSchemaVersion"] = wire
        runtime["policyDigest"] = policy_for(revision, wire).digest
        profile, _, configuration, _ = _profile(runtime)
        limits = configured_limits(
            profile,
            configuration,
            NS(
                allowance_id=None,
                ledger_id=runtime["budget"]["ledgerId"],
                call_cap=100,
                total_cost_cap_microusd=10000000,
            ),
        )
        rows.append(
            NS(
                kind=kind,
                model=model,
                provider=provider,
                runtime=runtime,
                profile=profile,
                configuration=configuration,
                limits=limits,
            )
        )
    return rows


def publish_phase(e, item, tmp, request):
    """No direct PUBLISHED append: original policy/evidence/authority transaction."""
    kind, model, provider = item.kind.lower(), item.model, item.provider
    original = json.loads((tmp / "publication-policy.json").read_text())
    baseline = e.models.get_revision(
        e.scope, original["baseline"]["modelId"], original["baseline"]["revisionId"]
    )
    exact = ExactModel(
        modelId=model.model_id, revisionId=model.revision_id, digest=model.digest
    )
    grants = (
        model_management_grant(
            ModelManagementOperation.PUBLISH, model.model_id, model.revision_id
        ),
        model_revision_grant(
            ExactModelBinding(model.model_id, model.revision_id, model.digest)
        ),
    )
    now = datetime.now(UTC)
    expiry = datetime.fromisoformat(e.command["expiresAt"])
    grant_request = GrantRequest(
        "phase-publication-" + kind,
        e.context.principal_id,
        e.context.scope,
        grants,
        "MODEL_PUBLICATION",
        GrantRequestStatus.PENDING,
        now,
    )
    e.authority.submit_request(
        grant_request,
        actor_id=e.context.principal_id,
        idempotency_key="request-" + kind,
        payload_digest="4" * 64,
        target_validation=lambda _: True,
        recovery_epoch=1,
    )
    e.authority.decide_request(
        GrantDecision(
            "phase-decision-" + kind,
            grant_request.request_id,
            "human:admin",
            "meta-admin",
            True,
            "ASSIGNED_DUTY",
            "TICKET",
            "5" * 64,
            "synthetic-policy",
            "test",
            now,
        ),
        grants=tuple(
            (GrantId("phase-grant-" + kind + str(i)), g, now, expiry)
            for i, g in enumerate(grants)
        ),
        expected_status=GrantRequestStatus.PENDING,
        idempotency_key="decision-" + kind,
        payload_digest="6" * 64,
        recovery_epoch=1,
    )
    standing = pin(
        tmp,
        kind + "-standing.json",
        dict(
            doesNotAssertIndividualReview=True,
            budgetIncreaseAuthorized=False,
            externalBusinessWritesAuthorized=False,
            noExpiryExtension=True,
            thisStageSubject=e.context.principal_id,
        ),
    )
    proof = verification_files(
        lambda name, value: pin(tmp, kind + "-" + name, value),
        model=model.digest,
        profile=model.connection_profile.digest,
        provider=dict(
            providerId=provider.provider_id,
            revisionId=provider.revision_id,
            digest=provider.digest,
            adapterContractId=provider.adapter_contract_id,
            adapterContractRevisionId=provider.adapter_contract_revision_id,
        ),
        standing=standing,
        source=original["sourcePolicy"],
    )
    verified = json.loads(Path(proof["codeVerification"]["path"]).read_text())
    verified["runtimeProfileDigest"] = item.profile.profile_digest
    proof["codeVerification"] = pin(tmp, kind + "-verification-final.json", verified)
    evidence = pin(
        tmp,
        kind + "-candidate-evidence.json",
        dict(
            modelDigest=model.digest,
            profileDigest=model.connection_profile.digest,
            adapterDigest=original["adapterDigest"],
            schemaDigest=proof["schemaDigest"],
            sourcePolicyDigest=original["sourcePolicy"]["sha256"],
            codeVerificationDigest=proof["codeVerification"]["sha256"],
            validationState="PASSED",
            externalWrites=False,
        ),
    )
    policy = {
        **copy.deepcopy(original),
        "policyVersion": "2",
        "baseline": dict(
            modelId=baseline.model_id,
            revisionId=baseline.revision_id,
            digest=baseline.digest,
        ),
        "candidate": exact.model_dump(),
        "provider": dict(
            providerId=provider.provider_id,
            revisionId=provider.revision_id,
            digest=provider.digest,
            adapterContractId=provider.adapter_contract_id,
            adapterContractRevisionId=provider.adapter_contract_revision_id,
        ),
        **proof,
        "standingAuthorization": standing,
        "candidateEvidence": evidence,
    }
    path = pin(tmp, kind + "-publication.json", policy)
    pricing = PostgresProviderCallBudget(
        e.authority.pool.conninfo,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=item.profile,
        ledger_id=e.current.ledger_id,
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=e.current.input_price,
        output_price_microusd_per_million_tokens=e.current.output_price,
        allowance_id=e.current.allowance_id,
        profile_pricing_root_digest=e.current.profile_pricing_root_digest,
    )
    request.addfinalizer(pricing.close)
    pricing.budget_extension = e.selection
    pricing.delegation_configuration = item.limits
    with pricing._connection() as c:
        prepare_revision(c, pricing)
    pricing.migrate_and_configure()
    authorization = GenerationAuthorizationReader(
        e.generation, e.authority, e.authority, recovery_epoch=1
    )
    published = ModelPolicyPublicationOwner(
        e.models, authorization, path["path"]
    ).publish(e.context, exact, "publish-" + kind, 1)
    assert published["candidate"] == exact.model_dump()
    runtime_pin = pin(tmp, kind + "-runtime.json", item.runtime)
    composition = build_draft_assistance_composition(
        database_url=e.authority.pool.conninfo,
        runtime_configuration_path=Path(runtime_pin["path"]),
        migrations_path=M,
    )
    request.addfinalizer(composition.close)
    return composition.service, runtime_pin
