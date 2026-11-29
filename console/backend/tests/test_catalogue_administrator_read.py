"""Real current D12 account/READ transaction, immutable synthetic stored result.

No model/TLS/transport or paid call: fixture creates original stored facts only.
"""

import copy
import json
import os
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from agent_console.authority_configuration import StaticGrant
from agent_console.authority_contracts import AuthorityError, ExactGrant, GrantSource
from agent_console.catalogue_administrator_read import read_original
from agent_console.catalogue_derived_read import project_catalogue_response
from agent_console.catalogue_dialogue_context import KEY as DIALOGUE_KEY
from agent_console.catalogue_dialogue_context import DialogueContextReader
from agent_console.catalogue_dialogue_input import DialogueBinding
from agent_console.catalogue_dialogue_protocol import DialoguePurposePolicy
from agent_console.catalogue_dialogue_provenance import provenance, validate
from agent_console.catalogue_invocation_provenance import KEY
from agent_console.catalogue_understanding_service import (
    CatalogueDraftAssistanceService,
)
from agent_console.conversation_actions import reference as source_reference
from agent_console.conversation_catalogue_input import dependency_digest, identity
from agent_console.conversation_relation_context import sealed_snapshot
from agent_console.conversation_source_input import read_selected
from agent_console.development_administrator import authorized
from agent_console.draft_assistance import (
    DraftAssistanceError,
    DraftInvocationState,
    DraftResponse,
    DraftResultKind,
    DraftScope,
)
from agent_console.draft_assistance_api import _payload
from agent_console.draft_assistance_authorization import (
    GrantAdministrationDraftAuthorization,
    read_grant,
)
from agent_console.draft_assistance_postgres import PostgresDraftAssistanceRepository
from agent_console.draft_assistance_postgres import _record as encode
from agent_console.knowledge_lifecycle_service import KnowledgeLifecycleService
from agent_console.knowledge_postgres import PostgresKnowledgeRepository
from agent_console.local_accounts import operate
from agent_console.native_loop_subject import require_original_subject
from agent_console.plan_suggestion_domain import ExactReference, PlanningError
from agent_console.planning_candidates import read_published
from agent_console.private_conversation import (
    ConversationError,
    PrivateConversations,
    digest,
)
from agent_console.resource_automation_policy import source_digest
from agent_console.resource_policy_contract import PolicyReview
from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization
from agent_console.workbench_prepared_resources import reference
from psycopg.types.json import Jsonb
from test_development_administrator import login, setup  # noqa: F401
from test_draft_assistance import build, context
from test_native_document_tools import SOURCE

pytestmark = pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="exclusive PostgreSQL required",
)

MIGRATIONS = Path(__file__).parents[1] / "migrations"


@pytest.fixture
def stored(setup):  # noqa: F811
    repo, generation, sessions, reader = setup
    _, owner = sessions.authenticate_session(login(sessions, "reviewer324").value)
    _, admin = sessions.authenticate_session(login(sessions, "devadmin").value)
    _, other = sessions.authenticate_session(login(sessions, "demo324").value)
    with repo.connection_scope() as c:
        for file in [
            "0046_private_conversation.sql",
            "0047_conversation_action_facts.sql",
        ]:
            c.execute((MIGRATIONS / file).read_text())
    current = [generation]
    reader._generation_provider = lambda: current[0]
    controller = NS(
        protected_request=lambda: nullcontext(current[0]),
        readiness=NS(recovery_epoch=1),
    )
    authorizer = WorkbenchOwnerAuthorization(controller, repo, reader)
    records = PrivateConversations(
        repo.pool.conninfo,
        lambda *a: {},
        lambda c, ctx: authorized(
            reader, ctx, generation=1, recovery_epoch=1, connection=c
        ),
    )
    chat = records.create(
        owner, {"title": "Stored catalogue result", "idempotencyKey": "original"}
    )["conversation_id"]
    mid = str(uuid4())
    stamp = datetime.now(UTC)
    with repo.connection_scope() as c:
        c.execute(
            "INSERT INTO private_conversation.messages(tenant_id,security_domain,"
            "conversation_id,message_id,sequence,author_id,content,disposition,"
            "request_key,request_digest,created_at) "
            "VALUES(%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s)",
            (
                *records.scope(owner),
                chat,
                mid,
                owner.principal_id,
                "Inspect original document",
                "GOAL_RECORDED",
                "message",
                "a" * 64,
                stamp,
            ),
        )
    store = PostgresKnowledgeRepository(
        repo.pool.conninfo, migration_path=MIGRATIONS / "0003_knowledge_operations.sql"
    )
    store.migrate()
    lifecycle = KnowledgeLifecycleService(store)
    scope = lifecycle.scope(*records.scope(owner))
    v = lifecycle.create(
        scope,
        owner.principal_id,
        "Synthetic original document",
        dict(
            sourceId="synthetic:admin-read",
            documentId="original",
            provenance="synthetic:isolated-stored-read-fixture",
            content=json.dumps(SOURCE),
        ),
    )["knowledge"]
    kid = v["knowledgeId"]
    v = lifecycle.validate(scope, kid, owner.principal_id, 1)["knowledge"]
    h = v["revisions"][-1]["digest"]
    basis = PolicyReview(
        "synthetic:isolated-test",
        "1",
        "a" * 64,
        "synthetic:read-fixture",
        "service:fixture",
        owner.principal_id,
        "b" * 64,
    )
    lifecycle.review(scope, kid, basis.issuer, 2, h, policy_basis=basis)
    v = lifecycle.publish(scope, kid, basis.issuer, 3, h)["knowledge"]
    ref = dict(resource_id=kid, revision_id=v["publishedRevisionId"], digest=h)
    with repo.connection_scope() as c:
        content, _ = read_published(
            c, scope, "KNOWLEDGE", ExactReference.model_validate(ref)
        )
    selected = dict(
        source=ref,
        sourceContentDigest=source_digest(content),
        sourceSchema=SOURCE["schemaVersion"],
    )
    service0, *_ = build()
    base = service0.begin(
        context(), key="synthetic stored original", content="Original"
    ).invocation
    value = replace(
        base,
        invocation_id=str(uuid4()),
        scope=DraftScope.from_context(owner),
        initiating_principal_id=owner.principal_id,
        state=DraftInvocationState.SUCCEEDED,
        result_kind=DraftResultKind.DIRECT_ANSWER,
        profile_revision_id="profile:admin-read-dialogue",
        terminal_observation_id="original-observation",
    )
    grants = (
        ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            reference("knowledge", kid, ref["revision_id"]),
        ),
        read_grant(value),
    )
    accounts = tuple(
        replace(
            a,
            grants=(
                *a.grants,
                *(StaticGrant(g, GrantSource.BROWSER_BOOTSTRAP) for g in grants),
            ),
        )
        if a.principal_id == owner.principal_id
        else a
        for a in generation.local_accounts
    )
    current[0] = replace(generation, local_accounts=accounts)
    automation = NS(bound_app=lambda call: NS(scope=lambda p: scope))
    src = authorizer.execute(
        owner,
        (grants[0],),
        operation="READ_ORIGINAL_TEST_SOURCE",
        payload={},
        path={},
        query={},
        handler=lambda call: json.loads(
            read_selected(automation, call, selected, frozen_binding=True)
        ),
    )
    policy = DialoguePurposePolicy(
        True,
        owner.principal_id,
        *records.scope(owner),
        value.profile_revision_id,
        "c" * 64,
        "d" * 64,
        stamp + timedelta(hours=1),
    )
    user = dict(
        messageId=mid, text="Inspect original document", createdAt=stamp.isoformat()
    )
    proof = DialogueContextReader._proof(
        owner,
        chat,
        mid,
        None,
        {"version": 0, "state": None},
        user,
        root=mid,
        prior=None,
        selection=None,
        messages=[user],
    )
    data = dict(
        candidates=[{**selected, "token": "a" * 64}],
        binding=identity(owner, chat, mid, 0),
        purposePolicyDigest=policy.policy_digest,
        status="AVAILABLE",
        complete=True,
        truncated=False,
    )
    # Original deterministic projection, produced before the stored record.
    from agent_console.catalogue_dialogue_protocol import project
    from agent_console.conversation_capability import describe

    raw = src["originalContent"]
    item = {
        **selected,
        "name": src["name"],
        "label": describe(raw, {"state": "UNVERIFIED", "operations": []})["label"],
        "periods": raw.get("periods", []),
        "documentTitles": [d["title"] for d in raw.get("documents", [])],
        "synthetic": True,
        "documentMetadata": [
            {k: d[k] for k in ("id", "title", "role", "scope") if k in d}
            for d in raw["documents"]
        ],
    }
    if isinstance(raw.get("title"), str):
        item["sourceTitle"] = raw["title"]
    frame = project([item], data["binding"], policy, complete=True)
    snapshot = sealed_snapshot(
        chat,
        mid,
        None,
        {
            "goal": None,
            "scope": None,
            "stage": "INITIAL_UNDERSTANDING",
            "currentQuestion": None,
        },
        goal_id=None,
    )
    snapshot["input"]["messageTimeBasis"] = {
        "createdAt": stamp.isoformat(),
        "kind": "ACTUAL_USER_MESSAGE_TIMESTAMP_NOT_SCHEDULE",
    }
    snapshot["contextDigest"] = digest(
        {
            "snapshot": snapshot["contextDigest"],
            "catalogue": frame["frameDigest"],
            "dialogue": proof["dialogueDigest"],
        }
    )
    port = NS(
        access=NS(authorizer=authorizer, records=records, automation=automation),
        policy=policy,
        clock=lambda: stamp,
        protocol="catalogue-dialogue.v1",
    )
    binding = DialogueBinding(port, owner, frame, snapshot, proof, "Original")
    proofdata = provenance(binding)
    value = replace(
        value,
        conversation_context={
            "contextDigest": snapshot["contextDigest"],
            "messageId": mid,
            KEY: proofdata,
            DIALOGUE_KEY: proof,
        },
        conversation_route={
            "candidateFrameDigest": frame["frameDigest"],
            "candidateDependenciesDigest": dependency_digest(frame["candidates"]),
            "dialogueDigest": proof["dialogueDigest"],
        },
    )
    draft_repo = PostgresDraftAssistanceRepository(
        repo.pool.conninfo, migration_path=MIGRATIONS / "0023_draft_assistance.sql"
    )
    draft_repo.migrate()
    # Declarative original facts, not model/approval/business execution.
    with repo.connection_scope() as c:
        c.execute(
            "INSERT INTO draft_assistance.contexts VALUES(%s,%s,%s,%s,%s)",
            (*records.scope(owner), value.context_id, owner.principal_id, stamp),
        )
        c.execute(
            "INSERT INTO draft_assistance.turns VALUES(%s,%s,%s,%s,1,1,NULL,%s)",
            (*records.scope(owner), value.context_id, value.turn_id, stamp),
        )
        c.execute(
            "INSERT INTO draft_assistance.invocations VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (
                *records.scope(owner),
                value.invocation_id,
                value.context_id,
                value.turn_id,
                owner.principal_id,
                stamp,
            ),
        )
        c.execute(
            "INSERT INTO draft_assistance.invocation_versions(namespace,"
            "security_domain,"
            "invocation_id,aggregate_version,state,record) VALUES(%s,%s,%s,%s,%s,%s)",
            (
                *records.scope(owner),
                value.invocation_id,
                value.aggregate_version,
                value.state.value,
                Jsonb(encode(value)),
            ),
        )
    service = object.__new__(CatalogueDraftAssistanceService)
    service.repository = draft_repo
    service.authorization = GrantAdministrationDraftAuthorization(NS(), authorizer)
    service.transport = NS(synthetic=True)
    service.profile = NS(profile_revision_id=value.profile_revision_id)
    service.catalogue_input = port
    port.service = service
    original_body = "Original retained assistant body, not a placeholder"
    source = source_reference("DRAFT", _payload(DraftResponse(value))["result"])
    assistant = str(uuid4())
    facts = dict(
        assistantResponse=True,
        invokedBy=owner.principal_id,
        state="SUCCEEDED",
        source=source,
        userMessageId=mid,
        requestKey="original-answer",
        response={**_payload(DraftResponse(value))["result"], "answer": original_body},
    )
    with repo.connection_scope() as c:
        c.execute(
            "INSERT INTO private_conversation.messages(tenant_id,security_domain,"
            "conversation_id,message_id,sequence,author_id,content,disposition,"
            "request_key,request_digest) VALUES(%s,%s,%s,%s,2,%s,%s,%s,%s,%s)",
            (
                *records.scope(owner),
                chat,
                assistant,
                owner.principal_id,
                original_body,
                "RECORDED",
                "assistant-message",
                "b" * 64,
            ),
        )
        c.execute(
            "INSERT INTO private_conversation.message_facts "
            "VALUES(%s,%s,%s,%s,'SOURCE',%s)",
            (*records.scope(owner), chat, assistant, Jsonb(facts)),
        )

    def source_read(viewer, target):
        actual = _payload(service.read(viewer, target["invocationId"]))["result"]
        assert source_reference("DRAFT", actual) == target
        return {"state": actual["state"]}

    records.facts_reader = NS(source_read=source_read)
    try:
        yield NS(
            repo=repo,
            generation=current,
            sessions=sessions,
            reader=reader,
            records=records,
            owner=owner,
            admin=admin,
            other=other,
            value=value,
            port=port,
            service=service,
            frame=frame,
            store=store,
            lifecycle=lifecycle,
            scope=scope,
            kid=kid,
            proofdata=proofdata,
            chat=chat,
            original_body=original_body,
            facts=facts,
            mid=mid,
            stamp=stamp,
        )
    finally:
        if records._connection_pool is not None:
            records._connection_pool.close()
        draft_repo.close()
        store.pool.close()


def test_actual_administrator_reads_original_dialogue_and_cannot_adopt_or_dispatch(
    stored,
):
    e = stored
    original = encode(e.value)
    owner_page = e.records.read_messages(e.owner, e.chat)
    admin_page = e.records.read_messages(e.admin, e.chat)
    assert owner_page["messages"][-1]["content"] == e.original_body
    assert admin_page["messages"][-1]["content"] == e.original_body
    assert admin_page["messages"][-1]["facts"]["invokedBy"] == e.owner.principal_id
    assert admin_page["messages"][-1]["facts"].get("readable") is not False
    own = e.service.read(e.owner, e.value.invocation_id)
    assert own.invocation == e.value
    actual = e.service.read(e.admin, e.value.invocation_id)
    assert (
        actual.invocation == e.value
        and actual.invocation.initiating_principal_id == e.owner.principal_id
    )
    observed = read_original(e.port, e.admin, actual.invocation)
    assert (
        observed["frameDigest"] == e.frame["frameDigest"]
        and observed["candidates"][0]["name"]
    )
    raw = _payload(actual)["result"]
    raw["answer"] = "Original stored body"
    visible = project_catalogue_response(e.port, e.admin, raw)
    assert (
        visible["answer"] == "Original stored body"
        and visible["catalogueObservation"]["state"] == "AS_SENT_METADATA_CURRENT_READ"
    )
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        validate(e.proofdata, e.admin, e.value)
    with pytest.raises(ValueError):
        require_original_subject(
            e.owner.principal_id, NS(principal_id=e.admin.principal_id)
        )
    for viewer in [
        e.other,
        replace(e.owner, principal_id=e.admin.principal_id),
        replace(
            e.admin, scope=type(e.admin.scope)("other", e.admin.scope.security_domain)
        ),
    ]:
        with pytest.raises(
            (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
        ):
            e.service.read(viewer, e.value.invocation_id)
    for field, new in [
        ("version", "future"),
        ("frameDigest", "e" * 64),
        ("dependenciesDigest", "f" * 64),
    ]:
        data = copy.deepcopy(e.proofdata)
        data[field] = new
        bad = replace(
            e.value, conversation_context={**e.value.conversation_context, KEY: data}
        )
        with pytest.raises(
            (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
        ):
            read_original(e.port, e.admin, bad)
    assert encode(e.service.read(e.owner, e.value.invocation_id).invocation) == original
    secret = login(e.sessions, "devadmin")
    _, logged_out = e.sessions.authenticate_session(secret.value)
    assert e.service.read(logged_out, e.value.invocation_id).invocation == e.value
    e.sessions.logout(secret.value, actor_id=logged_out.principal_id)
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        e.service.read(logged_out, e.value.invocation_id)
    _, e.admin = e.sessions.authenticate_session(login(e.sessions, "devadmin").value)
    assert e.service.read(e.admin, e.value.invocation_id).invocation == e.value
    # Loss of genuine role denies even when a caller keeps the same ID/session.
    e.generation[0] = replace(e.generation[0], development_administrator=False)
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        e.service.read(e.admin, e.value.invocation_id)
    e.generation[0] = replace(e.generation[0], development_administrator=True)
    assert e.service.read(e.admin, e.value.invocation_id).invocation == e.value
    operate(
        e.repo,
        e.generation[0].account_by_id("local-account:devadmin"),
        action="DISABLE",
        command_id="disable-admin-after-read",
        operator_id="operator:test",
        now=datetime.now(UTC),
    )
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        e.service.read(e.admin, e.value.invocation_id)


def test_actual_archived_source_denies_administrator_without_rewriting_original(stored):
    e = stored
    assert e.service.read(e.admin, e.value.invocation_id).invocation == e.value
    e.lifecycle.archive(e.scope, e.kid, e.owner.principal_id, 4)
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        e.service.read(e.admin, e.value.invocation_id)
    with e.repo.connection_scope() as c:
        actual = PostgresDraftAssistanceRepository._latest(
            c, e.value.scope, e.value.invocation_id
        )
    assert actual == e.value


def _persist(e, value):
    with e.repo.connection_scope() as c:
        c.execute(
            "INSERT INTO draft_assistance.invocations VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (
                *e.records.scope(e.owner),
                value.invocation_id,
                value.context_id,
                value.turn_id,
                e.owner.principal_id,
                e.stamp,
            ),
        )
        c.execute(
            "INSERT INTO "
            "draft_assistance.invocation_versions(namespace,security_domain,in"
            "vocation_id,aggregate_version,state,record) "
            "VALUES(%s,%s,%s,%s,%s,%s)",
            (
                *e.records.scope(e.owner),
                value.invocation_id,
                value.aggregate_version,
                value.state.value,
                Jsonb(encode(value)),
            ),
        )


def test_actual_legacy_catalogue_history_admin_and_owner_keep_original_record(stored):
    from agent_console.catalogue_invocation_provenance import VERSION
    from agent_console.conversation_catalogue_input import project

    e = stored
    items = [
        {
            **{
                k: v
                for k, v in x.items()
                if k not in {"token", "sourceTitle", "documentMetadata"}
            },
            "synthetic": True,
        }
        for x in e.frame["candidates"]
    ]
    shape = NS(maximum_candidates=8, maximum_frame_bytes=12000, policy_digest="d" * 64)
    frame = project(items, e.proofdata["binding"], shape)
    data = dict(
        version=VERSION,
        inputVersion="SERVER_AUTHORIZED_SOURCE_CANDIDATES_V1",
        frameDigest=frame["frameDigest"],
        dependenciesDigest=dependency_digest(frame["candidates"]),
        purposePolicyDigest="d" * 64,
        binding=frame["binding"],
        status=frame["status"],
        truncated=frame["truncated"],
        candidates=[
            {
                k: x[k]
                for k in ("source", "sourceContentDigest", "sourceSchema", "token")
            }
            for x in frame["candidates"]
        ],
    )
    snap = sealed_snapshot(
        e.chat,
        e.mid,
        None,
        {
            "goal": None,
            "scope": None,
            "stage": "INITIAL_UNDERSTANDING",
            "currentQuestion": None,
        },
    )
    snap["contextDigest"] = digest(
        {"snapshot": snap["contextDigest"], "catalogue": frame["frameDigest"]}
    )
    value = replace(
        e.value,
        invocation_id=str(uuid4()),
        conversation_context={KEY: data, "contextDigest": snap["contextDigest"]},
        conversation_route={
            "candidateFrameDigest": frame["frameDigest"],
            "candidateDependenciesDigest": data["dependenciesDigest"],
        },
    )
    _persist(e, value)
    # Exact ordinary READ is intentionally absent for the new legacy ID; admin
    # still needs its genuine current role and immutable original source proof.
    result = read_original(e.port, e.admin, value)
    assert result["frameDigest"] == frame["frameDigest"]
    assert e.service.read(e.admin, value.invocation_id).invocation == value
    assert KEY in value.conversation_context and encode(e.value) == encode(
        e.service.read(e.owner, e.value.invocation_id).invocation
    )


def test_actual_dialogue_prior_chain_same_archived_body_and_all_current_reads(
    stored, monkeypatch
):
    from agent_console.catalogue_dialogue_context import FIELDS
    from agent_console.catalogue_dialogue_protocol import project

    e = stored
    mid = str(uuid4())
    stamp = e.stamp + timedelta(seconds=1)
    user = dict(
        messageId=mid, text="Explain the previous result", createdAt=stamp.isoformat()
    )
    old_user = dict(
        messageId=e.mid, text="Inspect original document", createdAt=e.stamp.isoformat()
    )
    with e.repo.connection_scope() as c:
        c.execute(
            "INSERT INTO "
            "private_conversation.messages(tenant_id,security_domain,conversat"
            "ion_id,message_id,sequence,author_id,content,disposition,request_"
            "key,request_digest,created_at) "
            "VALUES(%s,%s,%s,%s,3,%s,%s,%s,%s,%s,%s)",
            (
                *e.records.scope(e.owner),
                e.chat,
                mid,
                e.owner.principal_id,
                user["text"],
                "RECORDED",
                "follow-user",
                "d" * 64,
                stamp,
            ),
        )
    prior = dict(
        invocationId=e.value.invocation_id,
        aggregateVersion=e.value.aggregate_version,
        contextId=e.value.context_id,
        turnId=e.value.turn_id,
        turnVersion=e.value.turn_version,
        profileRevisionId=e.value.profile_revision_id,
        terminalObservationId=e.value.terminal_observation_id,
        factMessageId=None,
        factDigest=digest(e.facts),
        frameDigest=e.frame["frameDigest"],
    )
    with e.repo.connection_scope() as c:
        prior["factMessageId"] = c.execute(
            "SELECT message_id FROM private_conversation.message_facts WHERE "
            "tenant_id=%s AND security_domain=%s AND conversation_id=%s",
            (*e.records.scope(e.owner), e.chat),
        ).fetchone()["message_id"]
    proof = DialogueContextReader._proof(
        e.owner,
        e.chat,
        mid,
        None,
        {"version": 1, "state": None},
        user,
        root=e.mid,
        prior=prior,
        selection=None,
        messages=[old_user, user],
    )
    proof["priorInputs"] = copy.deepcopy(e.proofdata["candidates"])
    proof["priorDrafts"] = [prior]
    proof["dialogueDigest"] = digest(
        {k: v for k, v in proof.items() if k != "dialogueDigest"}
    )
    items = [
        {**{k: v for k, v in x.items() if k != "token"}, "synthetic": True}
        for x in e.frame["candidates"]
    ]
    frame = project(
        items, identity(e.owner, e.chat, mid, 1), e.port.policy, complete=True
    )
    response = {
        **{k: copy.deepcopy(e.facts["response"].get(k)) for k in FIELDS},
        "priorSourceInference": copy.deepcopy(
            e.facts["response"].get("conversationRoute")
        ),
    }
    snap = DialogueContextReader.snapshot(
        e.chat, mid, proof, [old_user, user], response
    )
    snap["contextDigest"] = digest(
        {
            "snapshot": snap["contextDigest"],
            "catalogue": frame["frameDigest"],
            "dialogue": proof["dialogueDigest"],
        }
    )
    binding = DialogueBinding(e.port, e.owner, frame, snap, proof, "Follow-up")
    data = provenance(binding)
    value = replace(
        e.value,
        invocation_id=str(uuid4()),
        conversation_context={
            KEY: data,
            DIALOGUE_KEY: proof,
            "contextDigest": snap["contextDigest"],
            "messageId": mid,
        },
        conversation_route={
            "candidateFrameDigest": frame["frameDigest"],
            "candidateDependenciesDigest": dependency_digest(frame["candidates"]),
            "dialogueDigest": proof["dialogueDigest"],
        },
    )
    _persist(e, value)
    from agent_console import conversation_source_input
    from agent_console.catalogue_administrator_read import _frame

    source_reads = []
    original_read = conversation_source_input.read_selected

    def counted(automation, call, item, **kwargs):
        source_reads.append((call.context.principal_id, copy.deepcopy(item)))
        return original_read(automation, call, item, **kwargs)

    monkeypatch.setattr(conversation_source_input, "read_selected", counted)
    assert data["candidates"][0]["token"] != e.proofdata["candidates"][0]["token"]
    assert read_original(e.port, e.admin, value)["frameDigest"] == frame["frameDigest"]
    assert len(source_reads) == 1
    assert source_reads[0][0] == e.admin.principal_id
    # A new READ never reuses another request's body/permission result.
    source_reads.clear()
    assert read_original(e.port, e.admin, value)["frameDigest"] == frame["frameDigest"]
    assert len(source_reads) == 1
    for field in ["token", "frameDigest"]:
        broken = copy.deepcopy(data)
        if field == "token":
            broken["candidates"][0]["token"] = "f" * 64
            broken["dependenciesDigest"] = dependency_digest(broken["candidates"])
        else:
            broken["frameDigest"] = "f" * 64

        def check_frame(call, original_frame=broken):
            return _frame(
                original_frame,
                proof,
                lambda item: json.loads(
                    original_read(
                        e.port.access.automation, call, item, frozen_binding=True
                    )
                ),
            )

        with pytest.raises(
            DraftAssistanceError, match="CATALOGUE_ORIGINAL_FRAME_UNAVAILABLE"
        ):
            e.port.access.authorizer.execute(
                e.admin,
                (read_grant(value),),
                operation="READ_CATALOGUE_FRAME_TEST",
                payload={},
                path={},
                query={},
                handler=check_frame,
            )
    # Archive the chat: retain its readable history, do not turn READ into restart.
    with e.repo.connection_scope() as c:
        c.execute(
            "UPDATE private_conversation.conversations SET archived_at=now() "
            "WHERE tenant_id=%s AND security_domain=%s AND conversation_id=%s",
            (*e.records.scope(e.owner), e.chat),
        )
    assert read_original(e.port, e.admin, value)["frameDigest"] == frame["frameDigest"]
    assert (
        e.records.read_messages(e.admin, e.chat)["messages"][1]["content"]
        == e.original_body
    )
    # The ordinary source READ is independently current, not borrowed by viewer.
    a = e.generation[0].local_accounts
    e.generation[0] = replace(
        e.generation[0],
        local_accounts=tuple(
            replace(
                x, grants=tuple(g for g in x.grants if g.grant.owner != "KNOWLEDGE")
            )
            if x.principal_id == e.owner.principal_id
            else x
            for x in a
        ),
    )
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        e.service.read(e.owner, e.value.invocation_id)
    assert read_original(e.port, e.admin, value)["frameDigest"] == frame["frameDigest"]


def test_actual_zero_candidate_dialogue_qa_still_requires_real_admin_and_owner(stored):
    from agent_console.catalogue_dialogue_protocol import project

    e = stored
    frame = project(
        [],
        e.proofdata["binding"],
        e.port.policy,
        status="EMPTY_OR_NOT_READABLE",
        complete=True,
    )
    proof = copy.deepcopy(e.proofdata["dialogue"])
    snap = sealed_snapshot(
        e.chat,
        e.mid,
        None,
        {
            "goal": None,
            "scope": None,
            "stage": "INITIAL_UNDERSTANDING",
            "currentQuestion": None,
        },
        goal_id=None,
    )
    snap["input"]["messageTimeBasis"] = {
        "createdAt": e.stamp.isoformat(),
        "kind": "ACTUAL_USER_MESSAGE_TIMESTAMP_NOT_SCHEDULE",
    }
    snap["contextDigest"] = digest(
        {
            "snapshot": snap["contextDigest"],
            "catalogue": frame["frameDigest"],
            "dialogue": proof["dialogueDigest"],
        }
    )
    binding = DialogueBinding(e.port, e.owner, frame, snap, proof, "Original empty QA")
    data = provenance(binding)
    value = replace(
        e.value,
        invocation_id=str(uuid4()),
        conversation_context={
            KEY: data,
            DIALOGUE_KEY: proof,
            "contextDigest": snap["contextDigest"],
            "messageId": e.mid,
        },
        conversation_route={
            "candidateFrameDigest": frame["frameDigest"],
            "candidateDependenciesDigest": dependency_digest([]),
            "dialogueDigest": proof["dialogueDigest"],
        },
    )
    _persist(e, value)
    result = read_original(e.port, e.admin, value)
    assert (
        result["state"] == "AS_SENT_METADATA_CURRENT_READ"
        and result["candidates"] == []
    )
    with pytest.raises(
        (AuthorityError, DraftAssistanceError, ConversationError, PlanningError)
    ):
        read_original(e.port, e.other, value)
    with pytest.raises(DraftAssistanceError):
        validate(data, e.admin, value)


def test_source_cache_identity_excludes_token_but_never_schema_or_exact_tuple():
    from agent_console.catalogue_administrator_read import _source_identity
    from pydantic import ValidationError

    item = {
        "source": {
            "resource_id": "knowledge:one",
            "revision_id": "r1",
            "digest": "a" * 64,
        },
        "sourceContentDigest": "b" * 64,
        "sourceSchema": "document-review-source.v1",
        "token": "c" * 64,
    }
    assert _source_identity(item) == _source_identity({**item, "token": "d" * 64})
    for field, new in [
        ("resource_id", "knowledge:two"),
        ("revision_id", "r2"),
        ("digest", "d" * 64),
    ]:
        assert _source_identity(item) != _source_identity(
            {**item, "source": {**item["source"], field: new}}
        )
    assert _source_identity(item) != _source_identity(
        {**item, "sourceContentDigest": "d" * 64}
    )
    assert _source_identity(item) != _source_identity(
        {**item, "sourceSchema": "tabular-diagnostic-source.v1"}
    )
    with pytest.raises(ValidationError):
        _source_identity(
            {**item, "source": {**item["source"], "digest": "not-a-digest"}}
        )
