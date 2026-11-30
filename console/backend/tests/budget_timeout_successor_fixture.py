"""Normal Gov/publication/pricing/0082 owners; isolated synthetic authority only."""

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
from agent_console.catalogue_multisource_composition import parse_registered_profile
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
from agent_console.provider_budget_context_adoption import prepare
from agent_console.provider_profile_pricing import prepare_revision
from agent_console.task_delegation import configured_limits
from budget_context_adoption_fixture import M, pin
from budget_context_successor_fixture import setup_successor
from psycopg.types.json import Jsonb
from test_model_governance_postgres import fact
from test_model_policy_approval import verification_files


def setup_timeout(url, tmp, request, *, prior=None):
    tmp.mkdir(exist_ok=True)
    if prior is None:
        prior = setup_successor(
            url,
            tmp,
            request,
            byte_cap_transition=True,
            source_model9=True,
            namespace="s5-323-demo",
            domain="isolated-real-demo",
            subject="human:demo323-approver",
            authorization_digest="c59064288262b1227c0280bf504d463d58f1146d85cedeb289694402c1f29a6c",
        )

    donor = prepare(prior.owner, prior.command)
    donor_pin = pin(tmp, "v6-adopted-donor.json", donor)
    e = prior.original
    old = prior.model
    resolved = e.models.resolve_exact(
        e.scope, old.provider, old.endpoint, old.connection_profile
    )
    connection = replace(
        resolved.connection_profile,
        revision_id="connection-timeout120",
        request_timeout_seconds=120,
        digest="",
    )
    e.models.add_connection_profile_revision(connection)
    model = replace(
        old,
        revision_id="model-timeout120",
        revision=old.revision + 1,
        predecessor_revision_id=old.revision_id,
        connection_profile=connection.identity,
        digest="",
    )
    e.models.add_revision(model)
    e.models.append_fact(fact(model, 1, ModelLifecycleAction.VALIDATED))
    before = json.loads(Path(prior.command["newRuntime"]["path"]).read_text())
    runtime = copy.deepcopy(before)
    runtime.update(
        profileRevisionId="profile-v6-timeout120",
        profileDigest="8" * 64,
        totalTimeoutSeconds=120,
    )
    runtime["model"] = {
        "id": model.model_id,
        "revisionId": model.revision_id,
        "digest": model.digest,
    }
    runtime["connectionProfile"] = {
        "id": connection.profile_id,
        "revisionId": connection.revision_id,
        "digest": connection.digest,
    }
    profile, _, configuration, _ = parse_registered_profile(runtime)
    calculation = NS(
        allowance_id=None,
        ledger_id=prior.owner.ledger_id,
        call_cap=100,
        total_cost_cap_microusd=10000000,
    )
    limits = configured_limits(profile, configuration, calculation)
    owner = PostgresProviderCallBudget(
        url,
        migration_path=M / "0024_draft_provider_budget.sql",
        profile=profile,
        ledger_id=prior.owner.ledger_id,
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=prior.owner.input_price,
        output_price_microusd_per_million_tokens=prior.owner.output_price,
        allowance_id=prior.owner.allowance_id,
        profile_pricing_root_digest=prior.owner.profile_pricing_root_digest,
    )
    request.addfinalizer(owner.close)
    owner.budget_extension = e.selection
    owner.delegation_configuration = limits
    with owner._connection() as c:
        prepare_revision(c, owner)
    owner.migrate_and_configure()
    grants = (
        model_management_grant(
            ModelManagementOperation.PUBLISH, model.model_id, model.revision_id
        ),
        model_revision_grant(
            ExactModelBinding(model.model_id, model.revision_id, model.digest)
        ),
    )
    now = datetime.now(UTC)
    expiry = datetime.fromisoformat(prior.command["expiresAt"])
    grant_request = GrantRequest(
        "timeout-publication-request",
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
        idempotency_key="timeout-request",
        payload_digest="4" * 64,
        target_validation=lambda _: True,
        recovery_epoch=1,
    )
    e.authority.decide_request(
        GrantDecision(
            "timeout-publication-decision",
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
            (GrantId("timeout-grant-" + str(i)), g, now, expiry)
            for i, g in enumerate(grants)
        ),
        expected_status=GrantRequestStatus.PENDING,
        idempotency_key="timeout-decision",
        payload_digest="6" * 64,
        recovery_epoch=1,
    )
    auth = GenerationAuthorizationReader(
        e.generation, e.authority, e.authority, recovery_epoch=1
    )
    old_policy = json.loads((tmp / "publication-policy-v6.json").read_text())
    proof = verification_files(
        lambda name, value: pin(tmp, "timeout-" + name, value),
        model=model.digest,
        profile=connection.digest,
        provider=old_policy["provider"],
        standing=prior.command["standingAuthorization"],
        source=old_policy["sourcePolicy"],
    )
    verified = json.loads(Path(proof["codeVerification"]["path"]).read_text())
    verified["runtimeProfileDigest"] = profile.profile_digest
    proof["codeVerification"] = pin(tmp, "timeout-verification-final.json", verified)
    evidence = pin(
        tmp,
        "timeout-candidate-evidence.json",
        dict(
            modelDigest=model.digest,
            profileDigest=connection.digest,
            adapterDigest=old_policy["adapterDigest"],
            schemaDigest=proof["schemaDigest"],
            sourcePolicyDigest=old_policy["sourcePolicy"]["sha256"],
            codeVerificationDigest=proof["codeVerification"]["sha256"],
            validationState="PASSED",
            externalWrites=False,
        ),
    )
    exact = ExactModel(
        modelId=model.model_id, revisionId=model.revision_id, digest=model.digest
    )
    policy = {
        **old_policy,
        **proof,
        "policyVersion": "timeout-120",
        "baseline": dict(
            modelId=old.model_id, revisionId=old.revision_id, digest=old.digest
        ),
        "candidate": exact.model_dump(),
        "profileDigest": connection.digest,
        "candidateEvidence": evidence,
    }
    policy_pin = pin(tmp, "publication-policy-timeout.json", policy)
    published = ModelPolicyPublicationOwner(e.models, auth, policy_pin["path"]).publish(
        e.context, exact, "publish-timeout120", 1
    )
    command = {
        **prior.command,
        "commandId": "adopt-v6-timeout120",
        "oldConfiguration": prior.command["newConfiguration"],
        "newConfiguration": limits,
        "oldRuntime": prior.command["newRuntime"],
        "newRuntime": pin(tmp, "timeout-runtime.json", runtime),
        "codeVerification": proof["codeVerification"],
        "publicationDecisionId": published["decisionId"],
        "publicationDecisionDigest": digest(published),
        "predecessor": {
            "commandId": prior.command["commandId"],
            "recordDigest": _digest(donor),
            "record": donor_pin,
        },
    }
    command.pop("byteCapTransition")
    command["timeoutTransition"] = dict(
        schemaVersion="v6-total-timeout-60-to-120.v1",
        previousTotalTimeoutSeconds=60,
        totalTimeoutSeconds=120,
        oldRuntime=command["oldRuntime"],
        newRuntime=command["newRuntime"],
        oldModel=dict(
            modelId=old.model_id, revisionId=old.revision_id, digest=old.digest
        ),
        newModel=exact.model_dump(),
    )

    def invocation(number):
        cid, iid = (
            "context:timeout120:" + str(number),
            "invocation:timeout120:" + str(number),
        )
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
            decision = dict(request=record, fixture="SYNTHETIC_TIMEOUT_CONTEXT_ONLY")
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
        prior=prior,
        original=e,
        owner=owner,
        command=command,
        invocation=invocation,
        model=model,
    )


def check_retained_pg_reads(e, url, request, held_id):
    """Real persisted draft metadata + exact current READ SQL, no transport use."""
    from contextlib import nullcontext
    from datetime import timedelta

    from agent_console.catalogue_multisource_runtime import (
        RetainedMultisourceReadService,
    )
    from agent_console.draft_assistance import (
        DraftAssistanceService,
        DraftBindingSnapshot,
        DraftInvocation,
        DraftInvocationState,
        draft_invocation_target,
    )
    from agent_console.draft_assistance_authorization import (
        GrantAdministrationDraftAuthorization,
        read_grant,
    )
    from agent_console.draft_assistance_postgres import (
        PostgresDraftAssistanceRepository,
    )
    from agent_console.test_subject_dispatch import (
        ExactSubjectServices,
        SubjectServices,
    )
    from agent_console.test_subject_identity import TEST_SUBJECTS
    from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization

    old = e.prior.owner.profile
    repository = PostgresDraftAssistanceRepository(
        url, migration_path=M / "0023_draft_assistance.sql"
    )
    repository.migrate()
    request.addfinalizer(repository.close)
    now = datetime.now(UTC)
    values = []
    for n, state in enumerate(
        [
            DraftInvocationState.SUCCEEDED,
            DraftInvocationState.SUCCEEDED,
            DraftInvocationState.OUTCOME_UNKNOWN,
        ]
    ):
        identity = "synthetic-old-v6-turn-" + str(n)
        snapshot = DraftBindingSnapshot(
            "snapshot-" + str(n),
            "c" * 64,
            old.profile_revision_id,
            old.profile_digest,
            old.binding,
            old.provider_id,
            old.provider_revision_id,
            old.provider_digest,
            old.endpoint_id,
            old.endpoint_revision_id,
            old.endpoint_digest,
            old.connection_profile_id,
            old.connection_profile_revision_id,
            old.connection_profile_digest,
            old.adapter_id,
            old.adapter_revision,
            3,
        )
        value = DraftInvocation(
            context_id="old-context-" + str(n),
            turn_id="old-turn-" + str(n),
            turn_ordinal=1,
            turn_version=1,
            invocation_id=identity,
            snapshot_candidate_id=snapshot.snapshot_id,
            scope=old.scope,
            initiating_principal_id=e.original.context.principal_id,
            scoped_idempotency_key="old-key-" + str(n),
            commitment="a" * 64,
            commitment_algorithm="HMAC-SHA-256",
            canonicalization_version="draft-assistance-canonical.v1",
            pepper_reference="fixture",
            pepper_version="v1",
            created_at=now,
            replay_not_after=now + timedelta(minutes=10),
            profile_revision_id=old.profile_revision_id,
            request_target="draft-assistance:request:" + identity,
            model_target=draft_invocation_target(
                "old-context-" + str(n),
                "old-turn-" + str(n),
                identity,
                snapshot.snapshot_id,
                old.binding,
            ),
            state=state,
            snapshot=snapshot,
            budget_reservation_id=held_id if n == 2 else None,
            settlement_status="PENDING_RECONCILIATION" if n == 2 else "NOT_MEASURED",
        )
        saved, created = repository.claim(value)
        assert created and saved == value
        values.append(value)
    grants = tuple(read_grant(v) for v in values)
    req = GrantRequest(
        "retained-read-request",
        e.original.context.principal_id,
        e.original.context.scope,
        grants,
        "READ_RESULT",
        GrantRequestStatus.PENDING,
        now,
    )
    e.original.authority.submit_request(
        req,
        actor_id=e.original.context.principal_id,
        idempotency_key="retained-read-request",
        payload_digest="a" * 64,
        target_validation=lambda _: True,
        recovery_epoch=1,
    )
    e.original.authority.decide_request(
        GrantDecision(
            "retained-read-decision",
            req.request_id,
            "human:admin",
            "meta-admin",
            True,
            "ASSIGNED_DUTY",
            "TICKET",
            "b" * 64,
            "fixture-read-policy",
            "test",
            now,
        ),
        grants=tuple(
            (GrantId("retained-read-" + str(i)), g, now, now + timedelta(minutes=10))
            for i, g in enumerate(grants)
        ),
        expected_status=GrantRequestStatus.PENDING,
        idempotency_key="retained-read-decision",
        payload_digest="c" * 64,
        recovery_epoch=1,
    )
    reader = GenerationAuthorizationReader(
        e.original.generation,
        e.original.authority,
        e.original.authority,
        recovery_epoch=1,
    )
    # Test-only host barrier; real generation/grant reader and owner SQL.
    controller = NS(
        protected_request=lambda: nullcontext(e.original.generation),
        readiness=NS(recovery_epoch=1),
    )
    authorization = GrantAdministrationDraftAuthorization(
        NS(authorization=reader),
        WorkbenchOwnerAuthorization(controller, e.original.authority, reader),
    )
    calls = []

    class NeverTransport:
        synthetic = False

        def exchange(self, *args, **kwargs):
            calls.append("exchange")
            raise AssertionError("retained provider dispatch")

        def prepare(self, *args, **kwargs):
            calls.append("prepare")
            raise AssertionError("retained provider prepare")

    class NeverCredential:
        def resolve(self, *args, **kwargs):
            calls.append("credential")
            raise AssertionError("retained credential resolve")

    service = DraftAssistanceService(
        repository,
        old,
        authorization,
        NS(),
        NS(),
        NeverCredential(),
        NeverTransport(),
        NS(),
        NS(),
        e.prior.owner,
    )
    retained = RetainedMultisourceReadService(service)
    current = NS(profile=e.owner.profile)
    registry = ExactSubjectServices(
        [
            SubjectServices(subject, current, current, current, (retained,))
            for subject in TEST_SUBJECTS
        ],
        repository=repository,
    )
    for value in values:
        selected = registry.for_invocation(e.original.context, value.invocation_id)
        assert (
            selected is retained
            and selected.read(e.original.context, value.invocation_id).invocation
            == value
        )
    for operation in [
        "begin",
        "submit",
        "observe",
        "prepare",
        "cancel",
        "reject",
        "transport",
        "credentials",
        "budget",
    ]:
        try:
            getattr(retained, operation)
        except ValueError:
            pass
        else:
            raise AssertionError("retained write/transport exposed: " + operation)
    assert calls == []
    import pytest
    from agent_console.draft_assistance import DraftAssistanceError

    for bad_profile in (
        replace(old, profile_revision_id="wrong"),
        replace(old, profile_digest="0" * 64),
    ):
        bad_registry = ExactSubjectServices(
            [
                SubjectServices(
                    subject, current, current, current, (NS(profile=bad_profile),)
                )
                for subject in TEST_SUBJECTS
            ],
            repository=repository,
        )
        with pytest.raises(DraftAssistanceError):
            bad_registry.for_invocation(e.original.context, values[0].invocation_id)
    assert [repository.get(old.scope, v.invocation_id) for v in values] == values
    wrong = replace(e.original.context, principal_id="human:demo323-requester")
    import pytest
    from agent_console.draft_assistance import DraftAssistanceError

    with pytest.raises(DraftAssistanceError):
        retained.read(wrong, values[0].invocation_id)
    assert calls == []
