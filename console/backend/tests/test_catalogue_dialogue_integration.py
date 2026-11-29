# ruff: noqa: F401,F811,E501,RUF001 -- Shared fixtures, exact SQL/protocol and natural Chinese.
"""Actual PG claim/grants/worker/TLS/retention/history. Synthetic, not production."""

import copy
import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import ExactGrant
from agent_console.catalogue_dialogue_adapter import (
    DialogueCredentialResolver,
    DialogueUnderstandingTransport,
)
from agent_console.catalogue_dialogue_composition import install_dialogue_input
from agent_console.catalogue_dialogue_context import DialogueContextReader
from agent_console.catalogue_dialogue_protocol import (
    REVISION,
    WIRE,
    DialoguePurposePolicy,
)
from agent_console.catalogue_dialogue_runtime import configure as configure_dialogue
from agent_console.catalogue_dialogue_wire import INTENT_VERSION
from agent_console.catalogue_understanding_service import (
    CatalogueDraftAssistanceService,
)
from agent_console.context_call_admission import ContextCallAdmission
from agent_console.conversation_experience_admission import (
    LEDGER,
    ConversationExperienceAdmission,
)
from agent_console.conversation_relation_admission import RelationExperience
from agent_console.conversation_source_access import ConversationSourceAccess
from agent_console.draft_assistance_api import install_draft_assistance_routes
from agent_console.draft_assistance_authorization import (
    GrantAdministrationDraftAuthorization,
)
from agent_console.draft_provider_budget_postgres import (
    PostgresProviderCallBudget,
    _digest,
)
from agent_console.grant_administration_application import (
    GrantDecisionCommand,
    GrantRequestCommand,
    GrantRevocationCommand,
)
from agent_console.knowledge_lifecycle_service import KnowledgeLifecycleService
from agent_console.knowledge_postgres import PostgresKnowledgeRepository
from agent_console.openai_responses_draft_adapter import (
    ExactFileOpenAICredentialResolver,
)
from agent_console.provider_budget_allowance import prepare as prepare_allowance
from agent_console.provider_profile_pricing import prepare_revision
from agent_console.resource_policy_contract import PolicyReview
from agent_console.task_delegation import configured_limits, digest
from agent_console.workbench_bff import (
    PREFIX,
    SESSION_COOKIE,
    WorkbenchBffPolicy,
    create_workbench_bff,
)
from agent_console.workbench_prepared_resources import reference
from fastapi.testclient import TestClient
from test_context_call_admission import env
from test_local_accounts_postgres import login
from test_native_document_tools import SOURCE
from test_openai_responses_draft_adapter import (
    _completed,
    _configuration,
    _credential_file,
    _ResponsesHandler,
    mock_responses,
)
from test_owned_conversation_understanding import successor
from test_provider_budget_allowance import document as allowance_document
from test_recovery_bound_understanding import setup
from test_structured_understanding_wire import draft

MIGRATIONS = Path(__file__).parents[1] / "migrations"


def real_configuration(
    e, tmp_path, tls, *, normal=False, input_limit=150000, output_limit=2048
):
    server, cert, _ = tls
    cfg = replace(
        _configuration(server, cert, _credential_file(tmp_path)),
        maximum_input_tokens=input_limit,
        maximum_output_tokens=output_limit,
        maximum_response_bytes=100000,
        total_timeout_seconds=15,
    )
    previous = copy.copy(e.draft)
    previous.profile = replace(
        e.draft.profile,
        adapter_id="openai-responses-draft",
        adapter_revision="v4-structured-conversation",
        output_schema_version="conversation-understanding-wire.v4",
        maximum_input_bytes=input_limit,
        maximum_output_tokens=output_limit,
        total_timeout_seconds=15,
    )
    previous.transport = NS(configuration=cfg)
    budget = PostgresProviderCallBudget(
        e.repo.pool.conninfo,
        migration_path=MIGRATIONS / "0024_draft_provider_budget.sql",
        profile=previous.profile,
        ledger_id=LEDGER,
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=cfg.input_price_microusd_per_million_tokens,
        output_price_microusd_per_million_tokens=cfg.output_price_microusd_per_million_tokens,
    )
    budget.migrate_and_configure()
    root = e.admission
    authorization = "a" * 64
    allowance = allowance_document(budget, calls=20, cost=1000000)
    allowance["authorizationDigest"] = authorization
    saved = prepare_allowance(budget, allowance)
    budget.allowance_id = saved["allowanceId"]
    root.configuration = configured_limits(previous.profile, cfg, budget)
    root_path = tmp_path / "root-experience.json"
    doc = dict(
        schemaVersion="f3-conversation-experience.v2",
        tenantId="s5-323-demo",
        securityDomain="isolated-real-demo",
        subjectId=e.context.principal_id,
        accountId="local-account:reviewer324",
        authorizationDigest=authorization,
        conversations={"approved-conversation": "SYNTHETIC_DOCUMENT_REVIEW"},
        externalWrites=False,
        historyReadEnabled=True,
    )
    for key in (
        "ownedConversationUnderstanding",
        "predecessorSchemaVersion",
        "predecessorPolicyDigest",
    ):
        doc.pop(key, None)
    doc.update(
        schemaVersion="f3-conversation-experience.v2",
        configuration=root.configuration,
        allowanceId=saved["allowanceId"],
    )
    root_path.write_text(json.dumps(doc))
    root_path.chmod(0o600)
    root.experience = ConversationExperienceAdmission(root_path, root.configuration)
    successor(e, root_path, doc)
    path = tmp_path / "previous-v4.json"
    old_policy = dict(
        schemaVersion="f3-conversation-relation-admission.v1",
        predecessorUnderstandingPolicyDigest=root.experience.understanding_policy_digest,
        sharedAllowanceId=saved["allowanceId"],
        configuration=root.configuration,
        externalWrites=False,
        scopeMode="EXISTING_BUSINESS_WORK",
    )
    path.write_text(json.dumps(old_policy))
    path.chmod(0o600)
    old_admission = ContextCallAdmission(root.delegation, root.configuration)
    old_admission.experience = RelationExperience(root, path, root.configuration)
    previous.authorization = GrantAdministrationDraftAuthorization(
        root.delegation.grants, e.draft.authorization.owner_authorization
    )
    previous.authorization.context_admission = old_admission
    previous.budget = budget
    profile = replace(
        previous.profile,
        profile_revision_id="profile:final-dialogue",
        profile_digest="f" * 64,
        adapter_revision=REVISION,
        output_schema_version=WIRE,
    )
    with budget._connection() as c:
        root_record = c.execute(
            "SELECT record FROM draft_provider_budget.policies WHERE ledger_id=%s",
            (budget.ledger_id,),
        ).fetchone()["record"]
    final_budget = PostgresProviderCallBudget(
        e.repo.pool.conninfo,
        migration_path=MIGRATIONS / "0024_draft_provider_budget.sql",
        profile=profile,
        ledger_id=budget.ledger_id,
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=budget.input_price,
        output_price_microusd_per_million_tokens=budget.output_price,
        profile_pricing_root_digest=_digest(root_record),
        allowance_id=budget.allowance_id,
    )
    with final_budget._connection() as c:
        prepare_revision(c, final_budget)
    final_budget.migrate_and_configure()
    service = copy.copy(e.draft)
    service.__class__ = CatalogueDraftAssistanceService
    service.profile, service.budget = profile, final_budget
    service.transport = DialogueUnderstandingTransport(cfg)
    assert service.transport.isolation_enabled
    service.credentials = DialogueCredentialResolver(
        ExactFileOpenAICredentialResolver(
            cfg,
            expected_profile_revision_id=profile.profile_revision_id,
            expected_connection_profile_id=profile.connection_profile_id,
            expected_connection_profile_revision_id=profile.connection_profile_revision_id,
        )
    )
    purpose = DialoguePurposePolicy(
        True,
        e.context.principal_id,
        e.context.scope.tenant_id,
        e.context.scope.security_domain,
        profile.profile_revision_id,
        profile.profile_digest,
        "e" * 64,
        datetime.now(UTC) + timedelta(minutes=20),
    )
    cfg_limits = configured_limits(profile, cfg, final_budget)
    policy = {
        **old_policy,
        "schemaVersion": "f3-catalogue-dialogue-admission.v1",
        "scopeMode": "INITIAL_AND_UNSTARTED_GOAL_DIALOGUE",
        "configuration": cfg_limits,
        "predecessorRoutingPolicyDigest": old_admission.experience.understanding_policy_digest,
        "metadataPurpose": {
            **asdict(purpose),
            "expires_at": purpose.expires_at.isoformat(),
        },
        "metadataPurposeDigest": purpose.policy_digest,
    }
    policy_path = tmp_path / "dialogue.json"
    policy_path.write_text(json.dumps(policy))
    policy_path.chmod(0o600)
    if normal:
        from agent_console.catalogue_dialogue_runtime import (
            CatalogueDialogueComposition,
        )

        e.normal_dialogue = CatalogueDialogueComposition(service, policy_path)
        e.normal_dialogue.before_routes(
            root,
            previous,
            root.delegation.grants,
            e.draft.authorization.owner_authorization,
            None,
            final_budget,
        )
        admission = e.normal_dialogue.admission
    else:
        admission = configure_dialogue(
            service,
            root,
            old_admission,
            root.delegation.grants,
            e.draft.authorization.owner_authorization,
            policy_path,
        )
    return previous, service, purpose, budget, final_budget, admission


def publish_source(e):
    store = PostgresKnowledgeRepository(
        e.repo.pool.conninfo,
        migration_path=MIGRATIONS / "0003_knowledge_operations.sql",
    )
    store.migrate()
    lifecycle = KnowledgeLifecycleService(store)
    scope = lifecycle.scope(e.context.scope.tenant_id, e.context.scope.security_domain)
    value = lifecycle.create(
        scope,
        e.context.principal_id,
        "合成交接核对材料",
        dict(
            sourceId="synthetic:dialogue",
            documentId="synthetic:dialogue-document",
            provenance="synthetic:controlled-fixture",
            content=json.dumps(SOURCE, ensure_ascii=False),
        ),
    )["knowledge"]
    identity = value["knowledgeId"]
    value = lifecycle.validate(scope, identity, e.context.principal_id, 1)["knowledge"]
    h = value["revisions"][-1]["digest"]
    # Explicit synthetic policy fixture, not a claimed human review or real approval.
    basis = PolicyReview(
        "synthetic:isolated-test",
        "1",
        "a" * 64,
        "synthetic:policy-decision",
        "service:synthetic-fixture",
        e.context.principal_id,
        "b" * 64,
    )
    lifecycle.review(scope, identity, basis.issuer, 2, h, policy_basis=basis)
    value = lifecycle.publish(scope, identity, basis.issuer, 3, h)["knowledge"]
    ref = dict(resource_id=identity, revision_id=value["publishedRevisionId"], digest=h)
    grant = ExactGrant(
        "KNOWLEDGE",
        "READ_RESOURCE",
        reference("knowledge", identity, ref["revision_id"]),
    )
    grants = e.admission.delegation.grants
    generation = replace(
        grants.generation,
        requestability=(
            *grants.generation.requestability,
            RequestabilityRule(
                "KNOWLEDGE", "READ_RESOURCE", "knowledge:", "SYNTHETIC_READ"
            ),
        ),
    )
    grants._generation_provider = lambda: generation
    old_validator = grants.target_validator
    grants.target_validator = NS(
        is_known_exact_target=lambda ctx, member, **kw: (
            member == grant or old_validator.is_known_exact_target(ctx, member, **kw)
        )
    )
    request = grants.submit_request(
        e.context, GrantRequestCommand("SYNTHETIC_READ", (grant,), "source-read")
    )
    admin_secret = login(e.sessions, "devadmin")
    _, issuer = e.sessions.authenticate_session(admin_secret.value)
    decision = grants.decide_request(
        issuer,
        GrantDecisionCommand(
            request.request_id,
            True,
            "TEST_READ",
            "POLICY",
            "isolated-synthetic-read",
            None,
            datetime.now(UTC) + timedelta(minutes=30),
            "source-read-decision",
        ),
    )
    return store, ref, decision.grants[0]


def prepare_business_source(e, tmp_path):
    from unittest.mock import patch

    import catalogue_business_fixture as fixture
    import owned_business_consumer_support as support

    with e.repo.connection_scope() as c:
        for version in range(1, 13):
            c.execute(next(MIGRATIONS.glob(f"{version:04d}_*.sql")).read_text())
    source = copy.deepcopy(SOURCE)
    source["confirmedScope"] = (
        "production"  # Declared test input, also explicit actual user text.
    )
    with patch.object(support, "SOURCE", source):
        support.prepare_source(e)
    fixture.SOURCE = source
    e.actual_source_setup = source
    ref = e.consumer_refs["knowledge"]
    grants = e.admission.delegation.grants
    grant = ExactGrant(
        "KNOWLEDGE",
        "READ_RESOURCE",
        reference("knowledge", ref.resource_id, ref.revision_id),
    )
    generation = replace(
        grants.generation,
        requestability=(
            *grants.generation.requestability,
            RequestabilityRule(
                "KNOWLEDGE", "READ_RESOURCE", "knowledge:", "SYNTHETIC_READ"
            ),
        ),
    )
    grants._generation_provider = lambda: generation
    previous = grants.target_validator
    grants.target_validator = NS(
        is_known_exact_target=lambda ctx, member, **kw: (
            member == grant or previous.is_known_exact_target(ctx, member, **kw)
        )
    )
    requested = grants.submit_request(
        e.context,
        GrantRequestCommand("SYNTHETIC_READ", (grant,), "actual-business-source"),
    )
    secret = login(e.sessions, "devadmin")
    _, issuer = e.sessions.authenticate_session(secret.value)
    decision = grants.decide_request(
        issuer,
        GrantDecisionCommand(
            requested.request_id,
            True,
            "TEST_READ",
            "POLICY",
            "isolated-source",
            None,
            datetime.now(UTC) + timedelta(minutes=30),
            "actual-business-source-decision",
        ),
    )
    return None, ref.model_dump(), decision.grants[0]


def compose_business(e, previous, service, port, actions, app, frame, tmp_path):
    from agent_console.owned_business_postgres import migrate
    from agent_console.understanding_adoption_origin import AdoptionOrigin
    from catalogue_business_fixture import configure_scope_for_business_selection
    from test_owned_business_policy import document

    root = e.admission
    root.understanding_adoption = AdoptionOrigin(
        root, previous.authorization.context_admission, previous.profile, enabled=True
    )
    policy = document()
    policy.update(
        enabled=True,
        rootPolicyDigest=root.experience.policy_digest,
        rootUnderstandingPolicyDigest=root.experience.understanding_policy_digest,
        adoptionPolicyDigest=previous.authorization.context_admission.experience.understanding_policy_digest,
        allowanceId=root.experience.document.allowanceId,
        expiresAt=(datetime.now(UTC) + timedelta(minutes=25)).isoformat(),
    )
    selected = {
        k: frame["candidates"][0][k]
        for k in ("source", "sourceContentDigest", "sourceSchema")
    }
    policy["scopes"][0].update(
        source=selected["source"], sourceContentDigest=selected["sourceContentDigest"]
    )
    policy["scopes"][0]["documentRules"]["source"] = selected["source"]
    configure_scope_for_business_selection(e, selected, policy)
    path = tmp_path / "actual-standing.json"
    path.write_text(json.dumps(policy))
    path.chmod(0o600)
    import os
    from unittest.mock import patch

    with patch.dict(
        os.environ,
        {
            "OWNED_BUSINESS_ADMISSION_POLICY": str(path),
            "OWNED_BUSINESS_RETAINED_HISTORY_POLICIES": "[]",
        },
    ):
        e.normal_dialogue.after_actions(app, e.normal_automation, actions)
    e.normal_dialogue.require_configured(app)
    business = e.normal_dialogue.owner
    assert app.state.catalogue_source_selection is business.selection
    assert e.normal_automation.owned_business is business
    assert service.budget.owned_business is business.work_reader
    migrate(e.repo)
    e.business_owner = business
    return selected


def create_business_problem(e, service, value, selected):
    from agent_console.business_plan_postgres import PostgresProblemPlanUnitOfWork
    from agent_console.business_problem_application import BusinessProblemApplication
    from agent_console.business_problem_authorization import problem_resource
    from agent_console.business_problem_postgres import (
        PostgresBusinessProblemRepository,
    )
    from agent_console.business_problem_schemas import CreateBusinessProblem
    from agent_console.context_call_admission import bind_problem
    from agent_console.conversation_planning_admission import (
        ConversationPlanningAdmission,
    )
    from agent_console.conversation_work_authorization import (
        ConversationWorkAuthorization,
    )
    from agent_console.plan_suggestion_domain import ExactReference
    from agent_console.planning_call_admission import PlanningCallAdmission
    from agent_console.workbench_business_problem import OwnerPrincipal

    root = e.admission
    binding = service.profile.binding
    config = {
        **root.configuration,
        "model_target": f"model:invocation:plan-suggestion:{binding.resource_id}:{binding.revision_id}:{binding.digest}",
    }
    planning = PlanningCallAdmission(root.delegation, config)
    planning.conversation_experience = ConversationPlanningAdmission(root, config)
    work = ConversationWorkAuthorization(planning)
    create_grant = ExactGrant("BUSINESS_PROBLEM", "CREATE", problem_resource())
    members = {create_grant}
    grants = work.grants
    generation = grants.generation
    grants._generation_provider = lambda: replace(
        generation,
        requestability=(
            *generation.requestability,
            *(
                RequestabilityRule(
                    g.owner, g.action, g.exact_resource, work._purpose(g)
                )
                for g in members
            ),
        ),
    )
    prior = grants.target_validator
    grants.target_validator = NS(
        is_known_exact_target=lambda ctx, g, **kw: (
            g in members or prior.is_known_exact_target(ctx, g, **kw)
        )
    )
    command = CreateBusinessProblem(
        title=value["draft"]["title"],
        description=value["draft"]["description"],
        ownerId=e.context.principal_id,
        idempotencyKey="actual-business:problem",
    )
    payload = {**command.model_dump(), "draftInvocationId": value["invocationId"]}
    work.before(e.context, "CREATE_PROBLEM", payload, {}, (create_grant,))
    repository = PostgresBusinessProblemRepository(
        e.repo.pool.conninfo,
        migration_path=MIGRATIONS / "0013_business_problem_authority.sql",
        creator_receipt_migration_path=MIGRATIONS
        / "0020_business_problem_creator_receipt.sql",
    )
    old_cleanup = e.consumer_cleanup

    def cleanup():
        repository.pool.close()
        old_cleanup()

    e.consumer_cleanup = cleanup
    repository.migrate()
    app = BusinessProblemApplication(
        PostgresProblemPlanUnitOfWork(repository, None), None, None, None, None
    )

    def create(call):
        app.authority = call.authority
        principal = OwnerPrincipal(
            e.context.principal_id,
            e.context.scope.tenant_id,
            e.context.scope.security_domain,
        )
        created = app.create_problem(
            principal,
            command,
            connection=call.connection,
            receipt_policy_generation=call.policy_generation,
            receipt_recovery_epoch=call.recovery_epoch,
        )
        assert bind_problem(
            call.connection,
            e.context,
            created,
            value["invocationId"],
            retained_authorization=e.business_owner.admit,
        )
        return created

    created = service.authorization.owner_authorization.execute(
        e.context,
        (create_grant,),
        operation="CREATE_PROBLEM",
        payload=payload,
        path={},
        query={},
        handler=create,
    )
    identity = created["revision"]["business_problem_id"]
    members.update(
        (
            ExactGrant("BUSINESS_PROBLEM", "READ", problem_resource(identity)),
            ExactGrant("PLAN", "PREPARE", "plan:prepare:" + identity),
            ExactGrant("PLAN", "READ", "plan:prepared:" + identity),
            ExactGrant("MODEL_GOVERNANCE", "INVOKE_MODEL", config["model_target"]),
        )
    )
    work.after(e.context, "CREATE_PROBLEM", payload, created)
    with e.repo.connection_scope() as c:
        proof = planning.conversation_experience.require_source(
            planning, c, e.context, identity
        )
        assert proof[0]["understanding_input_source"] == selected
        ref = ExactReference(
            resource_id=identity,
            revision_id=created["revision"]["revision_id"],
            digest=created["revision"]["digest"],
        )
        current = e.business_owner.work_reader.work(c, e.context, ref)
        assert current.scope.source == ExactReference.model_validate(selected["source"])
        row = c.execute(
            "SELECT record FROM authorization_admin.owned_business_admissions WHERE admission_id=%s",
            (current.admission_id,),
        ).fetchone()["record"]
        assert (
            row["modelInputSource"] is None
            and row["selectedBusinessSource"] == selected
        )
    (
        e.created,
        e.business_app,
        e.business_repository,
        e.business_work,
        e.business_planning,
        e.business_members,
    ) = created, app, repository, work, planning, members
    return current


@pytest.mark.parametrize(
    "mode", ["empty", "source", "disconnect", "dialogue", "qa-dialogue", "business"]
)
def test_real_worker_tls_claim_retention_and_source_withdrawal(
    env, setup, mock_responses, tmp_path, mode, request, monkeypatch
):
    with_source = mode in {"source", "dialogue", "qa-dialogue", "business"}
    initial_utterance = (
        "审批是什么意思？" if mode == "qa-dialogue" else "交接材料帮我看看"
    )
    follow_utterance = "那审核呢？" if mode == "qa-dialogue" else "不是这份，先看上个月"
    if mode == "business":
        initial_utterance = "生产交接材料帮我看看，核对风险和缺项。"
    e = env
    e.context = e.reviewer
    e.sessions = setup[2]
    from contextlib import nullcontext

    from agent_console.draft_assistance_postgres import _invocation
    from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization

    grants = e.admission.delegation.grants
    generation = replace(
        grants.generation,
        requestability=tuple(
            RequestabilityRule(owner, action, prefix, purpose)
            for owner, action, prefix, purpose in (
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
            )
        ),
    )
    grants._generation_provider = lambda: generation

    def known(context, member, **kw):
        from agent_console.draft_assistance_authorization import (
            cancel_grant,
            model_grant,
            read_grant,
            request_grant,
        )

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
        for filename in (
            "0046_private_conversation.sql",
            "0047_conversation_action_facts.sql",
        ):
            c.execute((MIGRATIONS / filename).read_text())
    previous, service, purpose, budget, final_budget, _admission = real_configuration(
        e, tmp_path, mock_responses, normal=mode == "business"
    )
    from catalogue_failure_metadata import archive_failure, collect_metadata, tls_errors

    thread_error_types = []
    restore_tls_errors = tls_errors(mock_responses[0], thread_error_types)
    store = None
    try:
        if mode == "business":
            store, _ref, source_grant_id = prepare_business_source(e, tmp_path)
        elif with_source:
            store, _ref, source_grant_id = publish_source(e)
        app = create_workbench_bff(
            setup[2],
            e.draft.authorization.owner_authorization,
            WorkbenchBffPolicy("testserver", "https://testserver"),
            operations=(),
            conversation_database_url=e.repo.pool.conninfo,
            route_installers=(install_draft_assistance_routes(e.draft, previous),),
        )
        actions = app.state.conversation_actions

        class MetadataOwners:
            services = None
            grants = e.admission.delegation.grants

            @staticmethod
            def bound_app(call):
                return NS(
                    scope=lambda p: KnowledgeLifecycleService.scope(
                        p.tenant_id, p.security_domain
                    )
                )

        e.normal_automation = MetadataOwners()
        access = ConversationSourceAccess(
            e.normal_automation,
            e.draft.authorization.owner_authorization,
            actions.records,
            service,
        )
        reader = DialogueContextReader(
            actions.records,
            lambda *a: service,
            allowed_profiles=[service.profile.profile_revision_id],
        )
        if mode == "business":
            from hashlib import sha256

            from agent_console.native_document_resource_bundle import resource_content

            selected_setup = {
                "source": e.consumer_refs["knowledge"].model_dump(mode="json"),
                "sourceContentDigest": sha256(
                    resource_content(e.actual_source_setup, rule_bound=True)[
                        "knowledge"
                    ]["content"].encode()
                ).hexdigest(),
                "sourceSchema": e.actual_source_setup["schemaVersion"],
            }
            actual_selected = compose_business(
                e,
                previous,
                service,
                None,
                actions,
                app,
                {"candidates": [selected_setup]},
                tmp_path,
            )
            port = service.catalogue_input
        else:
            port = install_dialogue_input(
                app,
                service=service,
                predecessor=previous,
                access=access,
                policy=purpose,
                context_reader=reader,
            )
        e.admission.conversation_relation = service.authorization.context_admission
        sessions = setup[2]
        secret = login(sessions, "reviewer324")
        session, context = sessions.authenticate_session(secret.value)
        headers = {
            "origin": "https://testserver",
            "x-csrf-token": sessions.issue_csrf(session),
        }
        with TestClient(app, base_url="https://testserver") as client:
            client.cookies.set(SESSION_COOKIE, secret.value)
            made = client.post(
                PREFIX + "/conversations",
                json={"title": "合成自然会话", "idempotencyKey": "chat"},
                headers=headers,
            )
            assert made.status_code == 200, made.text
            e.conv = made.json()["result"]["conversation_id"]
            added = client.post(
                PREFIX + f"/conversations/{e.conv}/messages",
                json={
                    "content": initial_utterance,
                    "idempotencyKey": "first",
                    "expectedVersion": 0,
                },
                headers=headers,
            )
            assert added.status_code == 200, added.text
            e.message = added.json()["result"]["identity"]
            binding = port.prepare(context, e.conv, e.message)
            frame = binding.frame
            assert bool(frame["candidates"]) is with_source
            if mode == "business":
                assert actual_selected == {
                    k: frame["candidates"][0][k]
                    for k in ("source", "sourceContentDigest", "sourceSchema")
                }
            value = draft()
            value.update(relation="INDEPENDENT", currentQuestionToken=None)
            for slot in value["understanding"].values():
                if isinstance(slot, dict):
                    slot["sourceRefs"] = ["user:" + e.message]
            leaked_name = "合成交接核对材料" if with_source else "普通解释，无目录来源"
            if mode not in {"dialogue", "business"}:
                value.update(
                    kind="DIRECT_ANSWER",
                    intent="ANSWER",
                    understanding=[],
                    title=None,
                    description=None,
                    answer=leaked_name,
                )

            raw = dict(
                result=value,
                candidateSuggestions=[],
                sourceDecision=dict(
                    version=INTENT_VERSION,
                    intent="NONE",
                    token=None,
                    frameDigest=frame["frameDigest"],
                    dialogueDigest=binding.dialogue["dialogueDigest"],
                    userMessageDigest=binding.dialogue["userMessageDigest"],
                    evidence=[],
                    relevance="UNDETERMINED",
                    metadataEvidence=[],
                    criticalUnknowns=[],
                    selectionReason="",
                ),
            )
            _ResponsesHandler.response = _completed(raw)
            _ResponsesHandler.disconnect = mode == "disconnect"
            body = dict(
                idempotencyKey="actual-final-once",
                content=initial_utterance,
                conversationId=e.conv,
                conversationMessageId=e.message,
                conversationProtocol="catalogue-dialogue.v1",
            )
            dispatch_errors = []
            original_dispatch = service._dispatch

            def trace_dispatch(*args, **kwargs):
                try:
                    return original_dispatch(*args, **kwargs)
                except Exception as error:
                    current = error
                    while current is not None:
                        dispatch_errors.append((type(current).__name__, str(current)))
                        current = current.__cause__
                    raise

            service._dispatch = trace_dispatch
            result = client.post(
                PREFIX + "/draft-assistance/invocations", json=body, headers=headers
            ).json()
            if mode == "disconnect":
                assert result == {"reasonCode": "TRANSPORT_AMBIGUOUS"}
                from agent_console.draft_assistance import DraftScope
                from agent_console.private_conversation import digest as message_digest

                exact_key = "conversation:" + message_digest(
                    [e.conv, e.message, body["idempotencyKey"]]
                )
                original = service.repository.get_by_key(
                    DraftScope.from_context(context), context.principal_id, exact_key
                )
                assert original is not None
                readable = client.get(
                    PREFIX + "/draft-assistance/invocations/" + original.invocation_id
                )
                assert readable.status_code == 200, readable.text
                result = readable.json()
            assert "result" in result, (
                result,
                dispatch_errors,
                len(_ResponsesHandler.requests),
            )
            expected = "OUTCOME_UNKNOWN" if mode == "disconnect" else "SUCCEEDED"
            assert result["result"]["state"] == expected, result
            assert len(_ResponsesHandler.requests) == 1
            if mode != "disconnect":
                assert result["result"]["conversationDelivery"]["state"] == "SAVED"
            diagnostic = service.transport.last_deadline
            assert diagnostic["worker_pid"] != __import__("os").getpid()
            assert diagnostic["reaped"] is True
            replay = client.post(
                PREFIX + "/draft-assistance/invocations", json=body, headers=headers
            )
            assert replay.status_code in (200, 201), replay.text
            assert len(_ResponsesHandler.requests) == 1
            with e.repo.connection_scope() as c:
                counts = c.execute(
                    "SELECT (SELECT count(*) FROM draft_provider_budget.reservations WHERE ledger_id=%s) reservations, (SELECT count(*) FROM draft_provider_budget.settlements WHERE ledger_id=%s) settlements",
                    (budget.ledger_id, budget.ledger_id),
                ).fetchone()
                assert counts["reservations"] == 1
                assert counts["settlements"] == (0 if mode == "disconnect" else 1)
                before = c.execute(
                    "SELECT message_id,content,facts FROM private_conversation.messages JOIN private_conversation.message_facts USING(tenant_id,security_domain,conversation_id,message_id) WHERE conversation_id=%s ORDER BY sequence",
                    (e.conv,),
                ).fetchall()
            if mode in {"empty", "source"}:
                port.policy = replace(
                    port.policy, expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
                historical = client.get(PREFIX + f"/conversations/{e.conv}")
                assert historical.status_code == 200, historical.text
                assert leaked_name in historical.text
                # Completed-history READ does not renew model purpose/allowance.
                assert len(_ResponsesHandler.requests) == 1
                if with_source:
                    e.admission.delegation.grants.revoke_grant(
                        context,
                        GrantRevocationCommand(
                            source_grant_id, "TEST_SURRENDER", "surrender-source", True
                        ),
                    )
                    hidden = client.get(PREFIX + f"/conversations/{e.conv}")
                    assert hidden.status_code == 200, hidden.text
                    assert leaked_name not in hidden.text
                    assistant = [
                        m
                        for m in hidden.json()["result"]["messages"]
                        if m.get("facts", {}).get("assistantResponse")
                    ]
                    assert assistant and all(
                        m["facts"]["readable"] is False for m in assistant
                    )
                    with e.repo.connection_scope() as c:
                        after = c.execute(
                            "SELECT message_id,content,facts FROM private_conversation.messages JOIN private_conversation.message_facts USING(tenant_id,security_domain,conversation_id,message_id) WHERE conversation_id=%s ORDER BY sequence",
                            (e.conv,),
                        ).fetchall()
                    assert (
                        before == after
                    )  # Original text/facts retained; never rewritten/masked in storage.
                    assert len(_ResponsesHandler.requests) == 1
            if mode in {"dialogue", "qa-dialogue"}:
                original_result = result["result"]
                journal = client.post(
                    PREFIX + f"/conversations/{e.conv}/journey",
                    json={
                        "expectedVersion": 0,
                        "state": {
                            "phase": "CLARIFY",
                            "key": "original-goal",
                            "draft": original_result,
                        },
                    },
                    headers=headers,
                )
                assert journal.status_code == 200, journal.text
                current = client.get(PREFIX + f"/conversations/{e.conv}").json()[
                    "result"
                ]
                follow = client.post(
                    PREFIX + f"/conversations/{e.conv}/messages",
                    json={
                        "content": follow_utterance,
                        "idempotencyKey": "correction",
                        "expectedVersion": current["conversation"]["version"],
                    },
                    headers=headers,
                )
                assert follow.status_code == 200, follow.text
                follow_id = follow.json()["result"]["identity"]
                next_binding = port.prepare(context, e.conv, follow_id)
                assert next_binding.dialogue["rootMessageId"] == e.message
                assert (
                    next_binding.dialogue["prior"]["invocationId"]
                    == original_result["invocationId"]
                )
                assert next_binding.dialogue["priorDrafts"]
                assert next_binding.frame["frameDigest"] != frame["frameDigest"]
                assert (
                    next_binding.snapshot["input"]["serverUserMessages"][0]["text"]
                    == initial_utterance
                )
                assert (
                    next_binding.snapshot["input"]["currentQuestion"] is None
                )  # Never invent a pending question.
                second = draft()
                second.update(
                    kind="NEEDS_DATA",
                    relation="CURRENT_UNSTARTED_GOAL",
                    currentQuestionToken=None,
                    title=None,
                    description=None,
                    dataNeeds=["现有材料未标明期间，请确认本次核对哪一期间。"],
                    understanding=[],
                )
                if mode == "qa-dialogue":
                    assert next_binding.snapshot["input"]["goal"] is None
                    assert (
                        next_binding.snapshot["target"]["kind"]
                        == "CONVERSATION_CONTEXT"
                    )
                    second.update(
                        kind="DIRECT_ANSWER",
                        intent="ANSWER",
                        relation="INDEPENDENT",
                        answer="审核侧重核对资料与要求是否相符。",
                        dataNeeds=[],
                    )
                raw["result"] = second
                raw["sourceDecision"].update(
                    intent="ASK_BUSINESS_CHOICE",
                    frameDigest=next_binding.frame["frameDigest"],
                    dialogueDigest=next_binding.dialogue["dialogueDigest"],
                    userMessageDigest=next_binding.dialogue["userMessageDigest"],
                    evidence=[
                        {
                            "messageId": "user:" + follow_id,
                            "text": follow_utterance,
                        }
                    ],
                    criticalUnknowns=["PERIOD"],
                )
                if mode == "qa-dialogue":
                    raw["sourceDecision"].update(
                        intent="NONE", evidence=[], criticalUnknowns=[]
                    )
                _ResponsesHandler.response = _completed(raw)
                next_body = {
                    **body,
                    "idempotencyKey": "real-next-turn",
                    "content": follow_utterance,
                    "conversationMessageId": follow_id,
                }
                next_result = client.post(
                    PREFIX + "/draft-assistance/invocations",
                    json=next_body,
                    headers=headers,
                )
                assert next_result.status_code in (200, 201), next_result.text
                actual = next_result.json()["result"]
                assert actual["state"] == "SUCCEEDED" and actual["resultKind"] == (
                    "DIRECT_ANSWER" if mode == "qa-dialogue" else "NEEDS_DATA"
                ), actual
                assert actual["conversationRoute"]["relation"] == (
                    "INDEPENDENT" if mode == "qa-dialogue" else "CURRENT_UNSTARTED_GOAL"
                )
                assert (
                    actual["conversationRoute"]["sourceDecision"]["autoEligibility"]
                    == "NO_AUTOMATIC_ADOPTION"
                )
                assert actual["conversationDelivery"]["state"] == "SAVED"
                assert len(_ResponsesHandler.requests) == 2
                readagain = client.post(
                    PREFIX + "/draft-assistance/invocations",
                    json=next_body,
                    headers=headers,
                )
                assert readagain.status_code in (200, 201), readagain.text
                assert len(_ResponsesHandler.requests) == 2
            if mode == "business":
                original_result = result["result"]
                original_invocation = service.repository.get(
                    service.profile.scope, original_result["invocationId"]
                )
                assert original_invocation.input_source is None
                saved = client.post(
                    PREFIX + f"/conversations/{e.conv}/journey",
                    json={
                        "expectedVersion": 0,
                        "state": {
                            "phase": "CLARIFY",
                            "key": "business-goal",
                            "draft": original_result,
                        },
                    },
                    headers=headers,
                )
                assert saved.status_code == 200, saved.text
                command = dict(
                    version="catalogue-source-selection.v1",
                    requestKey="actual-choice",
                    invocationId=original_result["invocationId"],
                    expectedInvocationVersion=original_result["aggregateVersion"],
                    frameDigest=frame["frameDigest"],
                    candidateToken=frame["candidates"][0]["token"],
                    expectedJournalVersion=1,
                    expectedGoalId=None,
                    expectedPreviousSelectionDigest=None,
                )
                endpoint = (
                    PREFIX
                    + f"/conversations/{e.conv}/understanding-results/{e.message}/adoption"
                )
                choice = client.post(endpoint, json=command, headers=headers)
                assert choice.status_code == 200, choice.text
                receipt = choice.json()["result"]
                assert receipt["selection"]["modelInputSource"] is None
                assert receipt["selection"]["selectedBusinessSource"] == actual_selected
                replay_choice = client.post(endpoint, json=command, headers=headers)
                assert replay_choice.status_code == 200, replay_choice.text
                assert (
                    replay_choice.json()["result"]["recordDigest"]
                    == receipt["recordDigest"]
                )
                state = receipt["journal"]["state"]
                assert state["draft"].get("inputSource") is None
                proceed = client.post(
                    PREFIX + f"/conversations/{e.conv}/journey",
                    json={
                        "expectedVersion": receipt["journal"]["version"],
                        "state": {**state, "phase": "CREATE"},
                    },
                    headers=headers,
                )
                assert proceed.status_code == 200, proceed.text
                with e.repo.connection_scope() as c:
                    admitted = e.business_owner.admit(
                        c, context, original_result["invocationId"]
                    )
                    replay_admission = e.business_owner.admit(
                        c, context, original_result["invocationId"]
                    )
                    assert admitted[0] == replay_admission[0]
                    record = c.execute(
                        "SELECT record FROM authorization_admin.owned_business_admissions WHERE invocation_id=%s",
                        (original_result["invocationId"],),
                    ).fetchone()["record"]
                current_business = create_business_problem(
                    e, service, original_result, actual_selected
                )
                assert current_business.scope.source == e.consumer_refs["knowledge"]
                assert (
                    record["schemaVersion"] == "owned-business-admission.v2-catalogue"
                )
                assert (
                    record["modelInputSource"] is None
                    and record["selectedBusinessSource"] == actual_selected
                )
                assert (
                    service.repository.get(
                        service.profile.scope, original_result["invocationId"]
                    ).input_source
                    is None
                )
                assert len(_ResponsesHandler.requests) == 1
                from catalogue_trusted_successor_fixture import (
                    test_old_admission_gets_normal_explicit_successor_and_native_uses_new_fact as exercise,
                )

                e.selected_business_source = actual_selected
                e.business_result = original_result
                e.draft = service
                e.calls = _ResponsesHandler.requests
                e.business_model_call_count = len(e.calls)
                e.routing_sessions = sessions
                e.adoption_client, e.adoption_headers = client, headers
                e.assembly_case = "SUCCESS"
                exercise(e, tmp_path, request, monkeypatch)
                assert len(_ResponsesHandler.requests) == 1
    except BaseException as original_failure:
        archive_failure(
            original_failure,
            tmp_path / "private-failure-metadata" / "failure.json",
            lambda: collect_metadata(
                e, service, len(_ResponsesHandler.requests), thread_error_types
            ),
        )
        raise
    finally:
        restore_tls_errors()
        cleanup = getattr(e, "consumer_cleanup", None)
        if cleanup:
            cleanup()
        if store:
            store.pool.close()
        final_budget.close()
        budget.close()
