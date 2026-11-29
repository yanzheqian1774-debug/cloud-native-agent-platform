"""Real existing publication/budget owners around explicit synthetic authority."""

import copy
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
from agent_console.catalogue_multisource_composition import (
    parse_registered_profile,
    policy_digest,
)
from agent_console.catalogue_multisource_protocol import REVISION, WIRE
from agent_console.draft_provider_budget_postgres import (
    PostgresProviderCallBudget,
    _digest,
)
from agent_console.grant_administration_application import GenerationAuthorizationReader
from agent_console.model_binding_resolution import ExactModelBinding
from agent_console.model_governance import ModelLifecycleAction
from agent_console.model_governance_authorization import (
    ModelManagementOperation,
    model_management_grant,
    model_revision_grant,
)
from agent_console.model_policy_approval import ExactModel, digest
from agent_console.model_policy_approval_postgres import ModelPolicyPublicationOwner
from agent_console.provider_budget_context_adoption import migrate, prepare
from agent_console.provider_profile_pricing import prepare_revision
from agent_console.task_delegation import configured_limits
from budget_context_adoption_fixture import M, pin, setup
from psycopg.types.json import Jsonb
from test_model_governance_postgres import fact
from test_model_policy_approval import verification_files


def setup_successor(
    url,
    tmp,
    request,
    *,
    normal_env=None,
    tls=None,
    identity_migration=True,
    byte_cap_transition=False,
    **setup_options,
):
    e = setup(url, tmp, request, normal_env=normal_env, tls=tls, **setup_options)
    with e.authority.connection_scope() as c:
        if normal_env is None and identity_migration:
            c.execute((M / "0032_task_identity_continuity.sql").read_text())
        elif normal_env is not None:
            assert (
                c.execute(
                    "SELECT to_regclass("
                    "'authorization_admin.task_identity_transitions') AS name"
                ).fetchone()["name"]
                is not None
            )
    migrate(e.current)
    prior = prepare(e.current, e.command)
    prior_pin = pin(tmp, "v5-owner-receipt.json", prior)
    old = e.models.get_revision(
        e.scope,
        e.current.profile.binding.resource_id,
        e.current.profile.binding.revision_id,
    )
    resolved = e.models.resolve_exact(
        e.scope, old.provider, old.endpoint, old.connection_profile
    )
    provider = replace(
        resolved.provider,
        revision_id="provider-v6",
        adapter_contract_revision_id=REVISION,
        digest="",
    )
    model = replace(
        old,
        revision_id="model-v6",
        revision=old.revision + 1,
        predecessor_revision_id=old.revision_id,
        provider=provider.identity,
        digest="",
    )
    e.models.add_provider_revision(provider)
    e.models.add_revision(model)
    e.models.append_fact(fact(model, 1, ModelLifecycleAction.VALIDATED))
    before = json.loads(Path(e.command["newRuntime"]["path"]).read_text())
    runtime = copy.deepcopy(before)
    runtime.update(
        profileRevisionId="v6-profile",
        profileDigest="6" * 64,
        outputSchemaVersion=WIRE,
        policyDigest=policy_digest(),
    )
    runtime["adapter"]["revision"] = REVISION
    runtime["model"] = dict(
        id=model.model_id, revisionId=model.revision_id, digest=model.digest
    )
    runtime["provider"] = dict(
        id=provider.provider_id, revisionId=provider.revision_id, digest=provider.digest
    )
    if byte_cap_transition:
        runtime["maximumInputBytes"] = 65536
    profile, _, cfg, _budget = parse_registered_profile(runtime)
    calculation = NS(
        allowance_id=None,
        ledger_id=e.current.ledger_id,
        call_cap=100,
        total_cost_cap_microusd=10_000_000,
    )
    limits = configured_limits(profile, cfg, calculation)
    owner = PostgresProviderCallBudget(
        url,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=profile,
        ledger_id=e.current.ledger_id,
        call_cap=20,
        total_cost_cap_microusd=1_000_000,
        input_price_microusd_per_million_tokens=e.current.input_price,
        output_price_microusd_per_million_tokens=e.current.output_price,
        allowance_id=e.current.allowance_id,
        profile_pricing_root_digest=e.current.profile_pricing_root_digest,
    )
    request.addfinalizer(owner.close)
    owner.budget_extension = e.selection
    owner.delegation_configuration = limits
    with owner._connection() as c:
        prepare_revision(c, owner)
    owner.migrate_and_configure()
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
        "publication-request-v6",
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
        idempotency_key="request-v6",
        payload_digest="4" * 64,
        target_validation=lambda _: True,
        recovery_epoch=1,
    )
    e.authority.decide_request(
        GrantDecision(
            "publication-decision-v6",
            grant_request.request_id,
            "human:admin",
            "meta-admin",
            True,
            "ASSIGNED_DUTY",
            "TICKET",
            "5" * 64,
            "policy-issued",
            "test",
            now,
        ),
        grants=tuple(
            (GrantId("grant-v6-" + str(i)), g, now, expiry)
            for i, g in enumerate(grants)
        ),
        expected_status=GrantRequestStatus.PENDING,
        idempotency_key="decision-v6",
        payload_digest="6" * 64,
        recovery_epoch=1,
    )
    auth = GenerationAuthorizationReader(
        e.generation, e.authority, e.authority, recovery_epoch=1
    )
    original_policy = json.loads((tmp / "publication-policy.json").read_text())
    standing = pin(
        tmp,
        "standing-v6.json",
        dict(
            doesNotAssertIndividualReview=True,
            budgetIncreaseAuthorized=False,
            externalBusinessWritesAuthorized=False,
            noExpiryExtension=True,
            thisStageSubject=e.context.principal_id,
        ),
    )
    proof = verification_files(
        lambda name, value: pin(tmp, "v6-" + name, value),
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
        source=original_policy["sourcePolicy"],
    )
    verified = json.loads(Path(proof["codeVerification"]["path"]).read_text())
    verified["runtimeProfileDigest"] = profile.profile_digest
    proof["codeVerification"] = pin(tmp, "v6-verification-final.json", verified)
    evidence = pin(
        tmp,
        "v6-candidate-evidence.json",
        dict(
            modelDigest=model.digest,
            profileDigest=model.connection_profile.digest,
            adapterDigest=original_policy["adapterDigest"],
            schemaDigest=proof["schemaDigest"],
            sourcePolicyDigest=original_policy["sourcePolicy"]["sha256"],
            codeVerificationDigest=proof["codeVerification"]["sha256"],
            validationState="PASSED",
            externalWrites=False,
        ),
    )
    policy = {
        **original_policy,
        "policyVersion": "2",
        "baseline": dict(
            modelId=old.model_id, revisionId=old.revision_id, digest=old.digest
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
    policy_pin = pin(tmp, "publication-policy-v6.json", policy)
    published = ModelPolicyPublicationOwner(e.models, auth, policy_pin["path"]).publish(
        e.context, exact, "publish-original-v6", 1
    )
    command = {
        **e.command,
        "schemaVersion": "provider-budget-context-adoption-command.v2",
        "commandId": "exact-v5-to-v6",
        "oldConfiguration": e.command["newConfiguration"],
        "newConfiguration": limits,
        "oldRuntime": e.command["newRuntime"],
        "newRuntime": pin(tmp, "new-v6-runtime.json", runtime),
        "standingAuthorization": standing,
        "codeVerification": proof["codeVerification"],
        "publicationDecisionId": published["decisionId"],
        "publicationDecisionDigest": digest(published),
        "predecessor": dict(
            commandId=e.command["commandId"],
            recordDigest=_digest(prior),
            record=prior_pin,
        ),
    }

    if byte_cap_transition:
        command["byteCapTransition"] = dict(
            schemaVersion="v6-runtime-byte-cap.v1",
            previousMaximumInputBytes=16384,
            maximumInputBytes=65536,
            oldRuntime=command["oldRuntime"],
            newRuntime=command["newRuntime"],
            oldModel=dict(
                modelId=old.model_id, revisionId=old.revision_id, digest=old.digest
            ),
            newModel=dict(
                modelId=model.model_id,
                revisionId=model.revision_id,
                digest=model.digest,
            ),
            codecDigest=policy_digest(),
        )

    def invocation(number):
        cid, iid = "context:v6:" + str(number), "invocation:v6:" + str(number)
        created = datetime.now(UTC)
        record = dict(
            configuration=limits,
            authorization_digest=e.command["authorizationDigest"],
            budget_allowance_id=owner.allowance_id,
            experience_policy_digest="f" * 64,
        )
        with e.authority.connection_scope() as c:
            c.execute(
                "INSERT INTO authorization_admin.context_call_requests("
                "context_id,tenant_id,security_domain,subject_id,account_id,"
                "account_revision,first_invocation_id,record,digest,created_at) "
                "VALUES(%s,%s,%s,%s,%s,1,%s,%s,%s,%s)",
                (
                    cid,
                    e.scope.namespace,
                    e.scope.security_domain,
                    e.context.principal_id,
                    "fixture-account",
                    iid,
                    Jsonb(record),
                    _digest(record),
                    created,
                ),
            )
            decision = dict(request=record, fixture="SYNTHETIC_V6_CONTEXT_ONLY")
            c.execute(
                "INSERT INTO authorization_admin.context_call_decisions "
                "VALUES(%s,%s,1,%s,%s,%s,1,%s,%s,%s,%s,%s)",
                (
                    "admission:v6:" + str(number),
                    cid,
                    "policy:synthetic-fixture",
                    e.context.principal_id,
                    e.generation.generation,
                    "key:v6:" + str(number),
                    _digest(decision),
                    Jsonb(decision),
                    created,
                    e.command["expiresAt"],
                ),
            )
        return NS(
            scope=profile.scope,
            profile_revision_id=profile.profile_revision_id,
            invocation_id=iid,
            context_id=cid,
            initiating_principal_id=e.context.principal_id,
        )

    return NS(
        original=e,
        owner=owner,
        command=command,
        prior=prior,
        model=model,
        invocation=invocation,
    )
