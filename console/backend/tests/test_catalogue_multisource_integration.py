# ruff: noqa: F401,F811 -- Original isolated PostgreSQL/session and local TLS fixtures.
"""Normal typed v6 owner, single real worker/TLS request, immutable retained GET."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_multisource_selection import INFERENCE_VERSION
from agent_console.catalogue_multisource_wire import INTENT_VERSION
from agent_console.draft_assistance_api import install_draft_assistance_routes
from agent_console.native_document_resource_bundle import resource_content
from agent_console.private_conversation import digest
from agent_console.workbench_bff import (
    PREFIX,
    SESSION_COOKIE,
    WorkbenchBffPolicy,
    create_workbench_bff,
)
from agent_console.workbench_prepared_resources import reference
from catalogue_multisource_live_support import authority, knowledge_policy, services
from fastapi.testclient import TestClient
from test_catalogue_dialogue_integration import (
    compose_business,
    create_business_problem,
    prepare_business_source,
)
from test_context_call_admission import env
from test_local_accounts_postgres import login
from test_openai_responses_draft_adapter import (
    _completed,
    _ResponsesHandler,
    mock_responses,
)
from test_recovery_bound_understanding import setup
from test_structured_understanding_wire import draft


@pytest.mark.parametrize(
    "mode", ["business", "qa", "qa-metadata-unavailable", "legacy-qa"]
)
def test_normal_v6_post_worker_retention_and_read_only_replay(
    env, setup, mock_responses, tmp_path, monkeypatch, mode
):
    e = env
    _grants, authorizer = authority(e, setup, goal_schema=mode != "legacy-qa")
    previous, service, composition, budgets = services(e, tmp_path, mock_responses)
    prepare_business_source(e, tmp_path)
    actual_selected = dict(
        source=e.consumer_refs["knowledge"].model_dump(mode="json"),
        sourceContentDigest=hashlib.sha256(
            resource_content(e.actual_source_setup, rule_bound=True)["knowledge"][
                "content"
            ].encode()
        ).hexdigest(),
        sourceSchema=e.actual_source_setup["schemaVersion"],
    )
    store, read_policy, automation = knowledge_policy(e, tmp_path, count=15)
    target = read_policy.targets[0].model_copy(
        update=dict(
            resource=reference(
                "knowledge",
                actual_selected["source"]["resource_id"],
                actual_selected["source"]["revision_id"],
            ),
            digest=actual_selected["source"]["digest"],
        )
    )
    read_policy = read_policy.model_copy(
        update=dict(targets=(*read_policy.targets, target))
    )
    if mode == "qa-metadata-unavailable":
        read_policy = read_policy.model_copy(
            update={"expiresAt": datetime.now(UTC) - timedelta(seconds=1)}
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
    actions = app.state.conversation_actions
    e.normal_dialogue, e.normal_automation = composition, automation
    try:
        compose_business(
            e,
            previous,
            service,
            None,
            actions,
            app,
            {"candidates": [actual_selected]},
            tmp_path,
        )
        port = service.catalogue_input
        secret = login(setup[2], "reviewer324")
        session, ctx = setup[2].authenticate_session(secret.value)
        headers = {
            "origin": "https://testserver",
            "x-csrf-token": setup[2].issue_csrf(session),
        }
        utterance = "Check the notice." if mode == "business" else "What is a review?"
        with TestClient(app, base_url="https://testserver") as client:
            client.cookies.set(SESSION_COOKIE, secret.value)
            made = client.post(
                PREFIX + "/conversations",
                json={
                    "title": "Synthetic v6 conversation",
                    "idempotencyKey": "v6-chat",
                },
                headers=headers,
            )
            assert made.status_code == 200, made.text
            chat = made.json()["result"]["conversation_id"]
            added = client.post(
                PREFIX + f"/conversations/{chat}/messages",
                json={
                    "content": utterance,
                    "idempotencyKey": "first",
                    "expectedVersion": 0,
                },
                headers=headers,
            )
            assert added.status_code == 200, added.text
            message = added.json()["result"]["identity"]
            if mode == "legacy-qa":
                with e.repo.connection_scope() as c:
                    for name in (
                        "schema_migrations",
                        "slots",
                        "journals",
                        "messages",
                        "claimed_messages",
                        "result_adoptions",
                    ):
                        assert (
                            c.execute(
                                "SELECT to_regclass(%s) t",
                                ("conversation_goals." + name,),
                            ).fetchone()["t"]
                            is None
                        )
            bound = port.prepare(ctx, chat, message)
            frame = bound.frame
            assert len(frame["candidates"]) == (
                0 if mode == "qa-metadata-unavailable" else 16
            )
            assert frame["complete"] is (mode != "qa-metadata-unavailable")
            value = draft()
            value.update(relation="INDEPENDENT", currentQuestionToken=None)
            for slot in value["understanding"].values():
                if isinstance(slot, dict):
                    slot["sourceRefs"] = ["user:" + message]
            if mode != "business":
                value.update(
                    kind="DIRECT_ANSWER",
                    intent="ANSWER",
                    understanding=[],
                    title=None,
                    description=None,
                    answer="A synthetic explanation, without a task.",
                )
            chosen = (
                next(
                    c
                    for c in frame["candidates"]
                    if c["source"] == actual_selected["source"]
                )
                if mode == "business"
                else None
            )
            evidence = [
                dict(
                    messageId="user:" + message,
                    text=utterance,
                )
            ]
            raw = dict(
                result=value,
                candidateSuggestions=[
                    dict(token=chosen["token"], frameDigest=frame["frameDigest"])
                ]
                if chosen
                else [],
                candidateComparisons=[
                    dict(
                        token=c["token"],
                        frameDigest=frame["frameDigest"],
                        match="MATCH" if c["token"] == chosen["token"] else "NOT_MATCH",
                        reason="Controlled model inference, not semantic proof.",
                        userEvidence=evidence,
                        metadataEvidence=[
                            dict(path="name", valueDigest=digest(c["name"]))
                        ],
                    )
                    for i, c in enumerate(frame["candidates"])
                ]
                if chosen
                else [],
                sourceDecision=dict(
                    version=INTENT_VERSION,
                    intent="AUTO_USE_RELEVANT_UNIQUE" if chosen else "NONE",
                    token=chosen["token"] if chosen else None,
                    frameDigest=frame["frameDigest"],
                    dialogueDigest=bound.dialogue["dialogueDigest"],
                    userMessageDigest=bound.dialogue["userMessageDigest"],
                    evidence=evidence if chosen else [],
                    relevance="DIRECT_USER_GOAL_MATCH" if chosen else "UNDETERMINED",
                    metadataEvidence=[
                        dict(path="name", valueDigest=digest(chosen["name"]))
                    ]
                    if chosen
                    else [],
                    criticalUnknowns=[],
                    selectionReason="Controlled comparison" if chosen else "",
                ),
            )
            _ResponsesHandler.response = _completed(raw)
            body = dict(
                idempotencyKey="actual-v6-once",
                content=utterance,
                conversationId=chat,
                conversationMessageId=message,
                conversationProtocol="catalogue-multisource.v1",
            )
            response = client.post(
                PREFIX + "/draft-assistance/invocations", json=body, headers=headers
            )
            assert response.status_code in (200, 201), response.text
            result = response.json()["result"]
            (tmp_path / "v6-result.private.json").write_text(
                json.dumps(result, ensure_ascii=False, default=str)
            )
            assert (
                result["state"] == "SUCCEEDED" and len(_ResponsesHandler.requests) == 1
            ), {
                "state": result.get("state"),
                "reasonCode": result.get("reasonCode"),
                "requests": len(_ResponsesHandler.requests),
            }
            assert result["resultKind"] == (
                "DRAFT_READY" if mode == "business" else "DIRECT_ANSWER"
            )
            assert result["conversationDelivery"]["state"] == "SAVED"
            assert service.transport.last_deadline["reaped"] is True
            again = client.post(
                PREFIX + "/draft-assistance/invocations", json=body, headers=headers
            )
            assert again.status_code in (200, 201), again.text
            assert len(_ResponsesHandler.requests) == 1
            if mode == "business":
                saved = client.post(
                    PREFIX + f"/conversations/{chat}/journey",
                    json={
                        "expectedVersion": 0,
                        "state": {
                            "phase": "CLARIFY",
                            "key": "original-business-goal",
                            "userMessageId": message,
                            "question": utterance,
                            "draft": result,
                        },
                    },
                    headers=headers,
                )
                assert saved.status_code == 200, saved.text
                command = dict(
                    version=INFERENCE_VERSION,
                    requestKey="actual-v3-choice",
                    invocationId=result["invocationId"],
                    expectedInvocationVersion=result["aggregateVersion"],
                    frameDigest=frame["frameDigest"],
                    candidateToken=chosen["token"],
                    expectedJournalVersion=1,
                    expectedGoalId=None,
                    expectedPreviousSelectionDigest=None,
                    basis="SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
                    sourceDecisionDigest=result["conversationRoute"]["sourceDecision"][
                        "decisionDigest"
                    ],
                )
                endpoint = (
                    PREFIX
                    + f"/conversations/{chat}/understanding-results/{message}/adoption"
                )
                choice = client.post(endpoint, json=command, headers=headers)
                assert choice.status_code == 200, choice.text
                receipt = choice.json()["result"]
                assert receipt["selection"]["selectedBusinessSource"] == actual_selected
                assert receipt["selection"]["modelInputSource"] is None
                assert (
                    client.post(endpoint, json=command, headers=headers).json()[
                        "result"
                    ]["recordDigest"]
                    == receipt["recordDigest"]
                )
                state = receipt["journal"]["state"]
                proceed = client.post(
                    PREFIX + f"/conversations/{chat}/journey",
                    json={
                        "expectedVersion": receipt["journal"]["version"],
                        "state": {**state, "phase": "CREATE"},
                    },
                    headers=headers,
                )
                assert proceed.status_code == 200, proceed.text
                with e.repo.connection_scope() as c:
                    admitted = e.business_owner.admit(c, ctx, result["invocationId"])
                    assert (
                        e.business_owner.admit(c, ctx, result["invocationId"])[0]
                        == admitted[0]
                    )
                e.context = ctx
                current = create_business_problem(e, service, result, actual_selected)
                assert current.scope.source == e.consumer_refs["knowledge"]
                from agent_console.catalogue_business_work_reader import (
                    CatalogueBusinessWorkReader,
                )
                from agent_console.catalogue_multisource_runtime import reader_spec

                original_reader = e.business_owner.work_reader
                native_reader = CatalogueBusinessWorkReader(
                    original_reader.path,
                    original_reader.authorization,
                    original_reader.generation,
                    original_reader.recovery_epoch,
                    catalogue_admission=reader_spec(composition.policy_path),
                    selection=None,
                    environment=original_reader.environment,
                )
                with e.repo.connection_scope() as c:
                    native_work = native_reader.work(c, ctx, current.problem)
                assert native_work == current
                assert len(_ResponsesHandler.requests) == 1
            invocation = result["invocationId"]
            with e.repo.connection_scope() as c:
                before = c.execute(
                    "SELECT record FROM draft_assistance.invocation_versions"
                    " WHERE invocation_id=%s ORDER BY aggregate_version",
                    (invocation,),
                ).fetchall()
                counts = c.execute(
                    "SELECT (SELECT count(*) FROM draft_provider_budget.rese"
                    "rvations WHERE ledger_id=%s) reservations,(SELECT count"
                    "(*) FROM draft_provider_budget.settlements WHERE ledger"
                    "_id=%s) settlements",
                    (budgets[0].ledger_id, budgets[0].ledger_id),
                ).fetchone()
            assert counts == dict(reservations=1, settlements=1)
            port.policy = replace(
                port.policy, expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
            history = client.get(PREFIX + f"/conversations/{chat}")
            assert history.status_code == 200 and utterance in history.text, (
                history.text
            )
            assert len(_ResponsesHandler.requests) == 1
            with e.repo.connection_scope() as c:
                after = c.execute(
                    "SELECT record FROM draft_assistance.invocation_versions"
                    " WHERE invocation_id=%s ORDER BY aggregate_version",
                    (invocation,),
                ).fetchall()
            assert before == after
    finally:
        cleanup = getattr(e, "consumer_cleanup", None)
        if cleanup:
            cleanup()
        for budget in budgets:
            budget.close()
        store.pool.close()


@pytest.mark.parametrize("pending", [False, True])
def test_new_normal_composition_reads_v5_exact_profile_without_new_discovery_or_call(
    env, setup, mock_responses, tmp_path, monkeypatch, pending
):
    from agent_console.catalogue_dialogue_composition import install_dialogue_input
    from agent_console.catalogue_dialogue_context import DialogueContextReader
    from agent_console.catalogue_dialogue_runtime import load as load_old
    from agent_console.catalogue_dialogue_wire import INTENT_VERSION as OLD_INTENT
    from agent_console.conversation_source_access import ConversationSourceAccess
    from agent_console.draft_assistance import DraftResponse

    e = env
    _grants, authorizer = authority(e, setup)
    previous, current, composition, budgets = services(e, tmp_path, mock_responses)
    old = composition.retained_compositions[0].service
    prepare_business_source(e, tmp_path)
    selected = dict(
        source=e.consumer_refs["knowledge"].model_dump(mode="json"),
        sourceContentDigest=hashlib.sha256(
            resource_content(e.actual_source_setup, rule_bound=True)["knowledge"][
                "content"
            ].encode()
        ).hexdigest(),
        sourceSchema=e.actual_source_setup["schemaVersion"],
    )
    store, policy, automation = knowledge_policy(e, tmp_path, count=1)
    old_app = create_workbench_bff(
        setup[2],
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        operations=(),
        conversation_database_url=e.repo.pool.conninfo,
        route_installers=(install_draft_assistance_routes(e.draft, previous),),
    )
    access = ConversationSourceAccess(
        automation, authorizer, old_app.state.conversation_actions.records, old
    )
    reader = DialogueContextReader(
        access.records,
        lambda *a: old,
        allowed_profiles=[old.profile.profile_revision_id],
    )
    install_dialogue_input(
        old_app,
        service=old,
        predecessor=previous,
        access=access,
        policy=load_old(tmp_path / "dialogue.json").purpose(),
        context_reader=reader,
    )
    secret = login(setup[2], "reviewer324")
    session, ctx = setup[2].authenticate_session(secret.value)
    headers = {
        "origin": "https://testserver",
        "x-csrf-token": setup[2].issue_csrf(session),
    }
    if pending:
        monkeypatch.setattr(
            old,
            "_dispatch",
            lambda _context, invocation, _content: DraftResponse(invocation),
        )
    try:
        with TestClient(old_app, base_url="https://testserver") as client:
            client.cookies.set(SESSION_COOKIE, secret.value)
            made = client.post(
                PREFIX + "/conversations",
                json={
                    "title": "Actual retained v5 owner fixture",
                    "idempotencyKey": "old-chat",
                },
                headers=headers,
            )
            assert made.status_code == 200, made.text
            chat = made.json()["result"]["conversation_id"]
            added = client.post(
                PREFIX + f"/conversations/{chat}/messages",
                json={
                    "content": "What is a review?",
                    "idempotencyKey": "old-user",
                    "expectedVersion": 0,
                },
                headers=headers,
            )
            assert added.status_code == 200, added.text
            message = added.json()["result"]["identity"]
            binding = old.catalogue_input.prepare(ctx, chat, message)
            value = draft()
            value.update(
                kind="DIRECT_ANSWER",
                intent="ANSWER",
                relation="INDEPENDENT",
                currentQuestionToken=None,
                understanding=[],
                title=None,
                description=None,
                answer="Original v5 explanation.",
            )
            raw = dict(
                result=value,
                candidateSuggestions=[],
                sourceDecision=dict(
                    version=OLD_INTENT,
                    intent="NONE",
                    token=None,
                    frameDigest=binding.frame["frameDigest"],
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
            body = dict(
                idempotencyKey="original-v5-key",
                content="What is a review?",
                conversationId=chat,
                conversationMessageId=message,
                conversationProtocol="catalogue-dialogue.v1",
            )
            response = client.post(
                PREFIX + "/draft-assistance/invocations", json=body, headers=headers
            )
            assert response.status_code in (200, 201), response.text
            result = response.json()["result"]
            invocation = result["invocationId"]
            expected = "REQUESTED" if pending else "SUCCEEDED"
            assert result["state"] == expected, result.get("reasonCode")
            expected_calls = 0 if pending else 1
            assert len(_ResponsesHandler.requests) == expected_calls
        new_app = create_workbench_bff(
            setup[2],
            authorizer,
            WorkbenchBffPolicy("testserver", "https://testserver"),
            operations=(),
            conversation_database_url=e.repo.pool.conninfo,
            route_installers=(install_draft_assistance_routes(e.draft, previous),),
        )
        new_app.state.test_resource_read_policy = policy
        e.normal_dialogue, e.normal_automation = composition, automation
        compose_business(
            e,
            previous,
            current,
            None,
            new_app.state.conversation_actions,
            new_app,
            {"candidates": [selected]},
            tmp_path,
        )
        with e.repo.connection_scope() as c:
            before = c.execute(
                "SELECT record FROM draft_assistance.invocation_versions"
                " WHERE invocation_id=%s ORDER BY aggregate_version",
                (invocation,),
            ).fetchall()
        # Old purpose expiry is not a new purpose/Model10 READ requirement.
        old.catalogue_input.policy = replace(
            old.catalogue_input.policy,
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        with TestClient(new_app, base_url="https://testserver") as client:
            client.cookies.set(SESSION_COOKIE, secret.value)
            readable = client.get(
                PREFIX + "/draft-assistance/invocations/" + invocation
            )
            assert readable.status_code == 200, readable.text
            got = readable.json()["result"]
            assert got["state"] == expected and got["invocationId"] == invocation
            assert new_app.state.conversation_draft_service_for(ctx, invocation) is old
            assert (
                old.repository.get(old.profile.scope, invocation).profile_revision_id
                == old.profile.profile_revision_id
            )
            replay = client.post(
                PREFIX + "/draft-assistance/invocations", json=body, headers=headers
            )
            assert replay.status_code in (200, 201), replay.text
            assert replay.json()["result"]["invocationId"] == invocation
            assert replay.json()["result"]["state"] == expected
            assert len(_ResponsesHandler.requests) == expected_calls
            if not pending:
                assert (
                    "Original v5 explanation."
                    in client.get(PREFIX + f"/conversations/{chat}").text
                )
        with e.repo.connection_scope() as c:
            after = c.execute(
                "SELECT record FROM draft_assistance.invocation_versions"
                " WHERE invocation_id=%s ORDER BY aggregate_version",
                (invocation,),
            ).fetchall()
        assert before == after
    finally:
        cleanup = getattr(e, "consumer_cleanup", None)
        if cleanup:
            cleanup()
        for budget in budgets:
            budget.close()
        store.pool.close()


def test_real_partial_goal_schema_rejected_and_rolled_back(env, setup):
    from agent_console.conversation_goal_selection import message_is_unclaimed
    from agent_console.private_conversation import ConversationError

    e = env
    authority(e, setup, goal_schema=False)
    with e.repo.connection_scope() as c:
        c.execute("SAVEPOINT partial_schema_case")
        c.execute("CREATE SCHEMA conversation_goals")
        c.execute("CREATE TABLE conversation_goals.claimed_messages (message_id text)")
        with pytest.raises(ConversationError, match="CONVERSATION_GOALS_UNAVAILABLE"):
            message_is_unclaimed(c, e.reviewer, "no-chat", "no-message")
        c.execute("ROLLBACK TO SAVEPOINT partial_schema_case")
        assert (
            c.execute(
                "SELECT to_regclass('conversation_goals.claimed_messages') t"
            ).fetchone()["t"]
            is None
        )


def test_real_installed_goal_claim_and_unknown_fences_remain(env, setup):
    from agent_console.catalogue_multisource_claim import unresolved
    from agent_console.conversation_goal_selection import (
        message_is_unclaimed,
        require_claim_binding,
    )
    from agent_console.private_conversation import PrivateConversations
    from psycopg.types.json import Jsonb

    e = env
    authority(e, setup)
    ctx = e.business
    records = PrivateConversations(e.repo.pool.conninfo, lambda *_: None)
    chat = records.create(
        ctx, {"title": "Exact claim fence", "idempotencyKey": "claim-chat"}
    )["conversation_id"]
    message = records.mutate(
        ctx,
        chat,
        {
            "expectedVersion": 0,
            "idempotencyKey": "claim-message",
            "content": "A synthetic question.",
        },
        "message",
    )["identity"]
    candidate = replace(
        e.invocation,
        conversation_context={
            "conversationId": chat,
            "messageId": message,
            "goalId": None,
        },
    )
    proof = {
        "conversationId": chat,
        "rootMessageId": message,
        "goalId": None,
        "journeyKey": "same-work",
    }
    with e.repo.connection_scope() as c:
        c.execute("SAVEPOINT exact_fences")
        assert message_is_unclaimed(c, ctx, chat, message)
        require_claim_binding(c, candidate)
        assert not message_is_unclaimed(c, ctx, chat, message)
        old = c.execute(
            "SELECT aggregate_version,record FROM "
            "draft_assistance.invocation_versions WHERE invocation_id=%s "
            "ORDER BY aggregate_version DESC LIMIT 1",
            (e.invocation.invocation_id,),
        ).fetchone()
        unknown = {
            **old["record"],
            "state": "OUTCOME_UNKNOWN",
            "aggregateVersion": old["aggregate_version"] + 1,
            "conversationContext": {
                **candidate.conversation_context,
                "catalogueMultisourceContext": {
                    "version": "catalogue-multisource-context.v1",
                    **proof,
                },
            },
        }
        c.execute(
            "INSERT INTO draft_assistance.invocation_versions SELECT "
            "namespace,security_domain,invocation_id,%s,%s,%s,now() FROM "
            "draft_assistance.invocation_versions WHERE invocation_id=%s "
            "ORDER BY aggregate_version DESC LIMIT 1",
            (
                old["aggregate_version"] + 1,
                "OUTCOME_UNKNOWN",
                Jsonb(unknown),
                e.invocation.invocation_id,
            ),
        )
        assert unresolved(c, ctx, proof, except_invocation="different-new-invocation")
        assert not unresolved(
            c,
            ctx,
            {**proof, "conversationId": "different-chat"},
            except_invocation="different-new-invocation",
        )
        c.execute("ROLLBACK TO SAVEPOINT exact_fences")
        assert message_is_unclaimed(c, ctx, chat, message)
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions "
                "WHERE invocation_id=%s AND aggregate_version>%s",
                (e.invocation.invocation_id, old["aggregate_version"]),
            ).fetchone()["n"]
            == 0
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_provider_budget.reservations"
            ).fetchone()["n"]
            == 0
        )
